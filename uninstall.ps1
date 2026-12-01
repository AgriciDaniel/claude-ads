#Requires -Version 5.1
<#
.SYNOPSIS
    Paid Ads (Claude Ads) Uninstaller for Windows.
.DESCRIPTION
    Validates target roots and Windows manifest SID ACL ownership before
    delegating manifest-scoped removal to manage_install.py --uninstall.
#>

param(
    [ValidateSet('claude','codex','cursor','windsurf','gemini','goose','agents')]
    [string]$Target = 'claude',
    [string]$SkillDir = '',
    [string]$AgentDir = '',
    [switch]$DryRun
)

$ErrorActionPreference = "Stop"

function Get-PaidAdsUserHome {
    if (-not [string]::IsNullOrWhiteSpace($env:USERPROFILE)) { return $env:USERPROFILE }
    if (-not [string]::IsNullOrWhiteSpace($HOME)) { return $HOME }
    $H = [Environment]::GetFolderPath([Environment+SpecialFolder]::UserProfile)
    if (-not [string]::IsNullOrWhiteSpace($H)) { return $H }
    throw "Cannot determine the current user's home directory."
}

function Resolve-TargetPaths([string]$T) {
    $U = Get-PaidAdsUserHome
    switch ($T) {
        'claude'   { return @{ SkillBase = Join-Path $U ".claude\skills"; AgentDir = Join-Path $U ".claude\agents" } }
        'codex'    { return @{ SkillBase = Join-Path $U ".codex\skills"; AgentDir = Join-Path $U ".codex\agents" } }
        'cursor'   { return @{ SkillBase = Join-Path $U ".cursor\skills"; AgentDir = Join-Path $U ".cursor\agents" } }
        'windsurf' { return @{ SkillBase = Join-Path $U ".windsurf\skills"; AgentDir = Join-Path $U ".windsurf\agents" } }
        'gemini'   { return @{ SkillBase = Join-Path $U ".gemini\skills"; AgentDir = Join-Path $U ".gemini\agents" } }
        'goose'    { return @{ SkillBase = Join-Path $U ".config\goose\skills"; AgentDir = Join-Path $U ".config\goose\agents" } }
        'agents'   { return @{ SkillBase = Join-Path $U ".agents\skills"; AgentDir = Join-Path $U ".agents\agents" } }
        default    { throw "Unknown target: $T" }
    }
}

# Only forward -SkillDir/-AgentDir when the user supplied them. The default
# profile path (for example C:\Users\John (Contoso)) is derived by
# manage_install.py from USERPROFILE and never passes through its CLI path
# validator, which rejects ( ) & $ in user-typed values. A ~ form is forwarded
# unexpanded for the same reason; manage_install.py expands it itself.
function Get-ManageInstallDirArg([string]$Raw, [string]$Normalized) {
    if ($Raw -match '^~([\\/]|$)') { return $Raw }
    return $Normalized
}

function Test-InstallPath([string]$Path) {
    if ([string]::IsNullOrWhiteSpace($Path)) { return $false }
    if ($Path -match '[\;\&\|\$\(\)\<\>\`]' -or $Path -match '(^|[\\/])\.\.($|[\\/])' -or $Path -match '^[-]' -or $Path -match '^(\\\\|//)') { return $false }
    return $true
}

function Expand-PaidAdsHomePath([string]$Path) {
    if ($Path -eq '~') { return (Get-PaidAdsUserHome) }
    if ($Path -match '^~[\\/]') { return (Join-Path (Get-PaidAdsUserHome) $Path.Substring(2)) }
    if ($Path.StartsWith('~')) { throw "Unsupported ~user path. Use an absolute path or a path starting with ~/ or ~\" }
    return $Path
}

function Get-NormalizedInstallRoot([string]$Path) {
    # Resolve relative paths against the PowerShell location, not the .NET process
    # directory, which Set-Location does not update on Windows PowerShell 5.1.
    $Full = [IO.Path]::GetFullPath($ExecutionContext.SessionState.Path.GetUnresolvedProviderPathFromPSPath($Path)); $Root = [IO.Path]::GetPathRoot($Full)
    $Cmp = if ([Environment]::OSVersion.Platform -eq [PlatformID]::Win32NT) { [StringComparison]::OrdinalIgnoreCase } else { [StringComparison]::Ordinal }
    if ($Full.Equals($Root, $Cmp)) { return $Full }
    return $Full.TrimEnd([char[]]@([IO.Path]::DirectorySeparatorChar, [IO.Path]::AltDirectorySeparatorChar))
}

function Assert-CurrentUserOwnedFile([string]$Path) {
    if ([Environment]::OSVersion.Platform -ne [PlatformID]::Win32NT) { return }
    $Id = [System.Security.Principal.WindowsIdentity]::GetCurrent()
    $Sec = [System.Security.AccessControl.AccessControlSections]::Owner
    $Acl = if ($PSVersionTable.PSEdition -eq 'Core') {
        [System.IO.FileSystemAclExtensions]::GetAccessControl([System.IO.FileInfo]::new($Path), $Sec)
    } else { [System.IO.File]::GetAccessControl($Path, $Sec) }
    $Owner = $Acl.GetOwner([System.Security.Principal.SecurityIdentifier])
    # An elevated admin session creates files owned by BUILTIN\Administrators, so accept
    # that owner only while the caller is elevated; never trust other caller groups.
    $Admins = [System.Security.Principal.SecurityIdentifier]::new('S-1-5-32-544')
    $Ok = ($null -ne $Id.User -and $null -ne $Owner) -and (($Owner.Value -ieq $Id.User.Value) -or
        (($Owner.Value -ieq $Admins.Value) -and ([System.Security.Principal.WindowsPrincipal]::new($Id)).IsInRole($Admins)))
    if (-not $Ok) {
        if ($null -ne $Owner -and $Owner.Value -ieq $Admins.Value) {
            throw "Ownership manifest is not owned by the current Windows principal: $Path. It was written from an elevated (Run as administrator) PowerShell; re-run this command from an elevated PowerShell."
        }
        throw "Ownership manifest is not owned by the current Windows principal: $Path"
    }
}

function Find-AnyPython {
    $Specs = @()
    if (-not [string]::IsNullOrWhiteSpace($env:CLAUDE_ADS_PYTHON)) {
        $Specs += ,@($env:CLAUDE_ADS_PYTHON)
    } else {
        $Specs += ,@('py','-3.13'), ,@('py','-3.12'), ,@('py','-3.11'), ,@('python'), ,@('python3')
    }
    foreach ($S in $Specs) {
        $Cmd = Get-Command $S[0] -ErrorAction SilentlyContinue
        if ($null -eq $Cmd) { continue }
        $Extra = if ($S.Count -gt 1) { $S[1..($S.Count - 1)] } else { @() }
        try {
            $Out = & $Cmd.Source @Extra -c "import sys; print(sys.executable if sys.version_info >= (3,9) else '')" 2>$null
            if ($LASTEXITCODE -eq 0 -and -not [string]::IsNullOrWhiteSpace($Out)) { return ($Out | Select-Object -Last 1).Trim() }
        } catch { continue }
    }
    return $null
}

function Main {
    $Paths = Resolve-TargetPaths $Target
    $SkillBase = Get-NormalizedInstallRoot $(if ($SkillDir) { if (-not (Test-InstallPath $SkillDir)) { throw "Invalid -SkillDir" }; Expand-PaidAdsHomePath $SkillDir } else { $Paths.SkillBase })
    $AgentDirResolved = Get-NormalizedInstallRoot $(if ($AgentDir) { if (-not (Test-InstallPath $AgentDir)) { throw "Invalid -AgentDir" }; Expand-PaidAdsHomePath $AgentDir } else { $Paths.AgentDir })

    foreach ($Name in @(".paid-ads-$Target.manifest.json", ".claude-ads-$Target.manifest.json", ".claude-ads-$Target.manifest")) {
        $MPath = Join-Path $SkillBase $Name
        $Item = Get-Item -LiteralPath $MPath -Force -ErrorAction SilentlyContinue
        if ($null -ne $Item) {
            if ($Item.PSIsContainer -or (($Item.Attributes -band [IO.FileAttributes]::ReparsePoint) -ne 0)) { throw "Refusing reparse-point uninstall path: $MPath" }
            Assert-CurrentUserOwnedFile $MPath
        }
    }

    $PythonExe = Find-AnyPython
    $Manage = Join-Path $PSScriptRoot "plugins\paid-ads\scripts\manage_install.py"
    if (-not (Test-Path -LiteralPath $Manage)) { $Manage = Join-Path $SkillBase "ads\scripts\manage_install.py" }
    if (-not $PythonExe -or -not (Test-Path -LiteralPath $Manage)) {
        throw "Python 3.9+ and manage_install.py are required for safe manifest-verified uninstall."
    }

    $PyArgs = @($Manage, "--uninstall", "--target", $Target)
    if ($SkillDir) { $PyArgs += @("--skill-dir", (Get-ManageInstallDirArg $SkillDir $SkillBase)) }
    if ($AgentDir) { $PyArgs += @("--agent-dir", (Get-ManageInstallDirArg $AgentDir $AgentDirResolved)) }
    if ($DryRun) { $PyArgs += "--dry-run" }
    & $PythonExe @PyArgs
    if ($LASTEXITCODE -ne 0) { exit $LASTEXITCODE }
}

Main
