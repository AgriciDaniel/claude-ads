#Requires -Version 5.1
<#
.SYNOPSIS
    Paid Ads (Claude Ads) Installer for Windows (pre-trust wrapper).
.EXAMPLE
    .\install.ps1 -Source local
.EXAMPLE
    .\install.ps1 -DepsOnly
.EXAMPLE
    .\install.ps1 -Source git -Ref v3.0.0
.NOTES
    Prefer a host-native plugin install or a tagged release archive verified
    with SHA256SUMS (checksummed, not signed). -Source git clones default
    branch HEAD (unpinned, not a verified release) unless -Ref is given; a
    pinned git ref is not a checksum-verified release, and it is not signed.
#>

param(
    [ValidateSet('claude','codex','cursor','windsurf','gemini','goose','agents')]
    [string]$Target = 'claude',
    [string]$SkillDir = '',
    [string]$AgentDir = '',
    [ValidateSet('auto','local','git')]
    [string]$Source = 'auto',
    [string]$RepoDir = '',
    [string]$Ref = '',
    [switch]$NoDeps,
    [switch]$DepsOnly,
    [switch]$DryRun
)

$RefWasSupplied = $PSBoundParameters.ContainsKey('Ref')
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
        'claude'   { return @{ SkillBase = Join-Path $U ".claude\skills"; AgentDir = Join-Path $U ".claude\agents"; AllowPip = $true } }
        'codex'    { return @{ SkillBase = Join-Path $U ".codex\skills"; AgentDir = Join-Path $U ".codex\agents"; AllowPip = $true } }
        'cursor'   { return @{ SkillBase = Join-Path $U ".cursor\skills"; AgentDir = Join-Path $U ".cursor\agents"; AllowPip = $false } }
        'windsurf' { return @{ SkillBase = Join-Path $U ".windsurf\skills"; AgentDir = Join-Path $U ".windsurf\agents"; AllowPip = $false } }
        'gemini'   { return @{ SkillBase = Join-Path $U ".gemini\skills"; AgentDir = Join-Path $U ".gemini\agents"; AllowPip = $false } }
        'goose'    { return @{ SkillBase = Join-Path $U ".config\goose\skills"; AgentDir = Join-Path $U ".config\goose\agents"; AllowPip = $false } }
        'agents'   { return @{ SkillBase = Join-Path $U ".agents\skills"; AgentDir = Join-Path $U ".agents\agents"; AllowPip = $false } }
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

function Test-GitRef([string]$Value) {
    if ([string]::IsNullOrEmpty($Value) -or $Value.Length -gt 100) { return $false }
    if ($Value -cnotmatch '\A[A-Za-z0-9._/-]+\z' -or $Value -match '^[-./]') { return $false }
    if ($Value.Contains('..') -or $Value.Contains('//') -or $Value.EndsWith('/')) { return $false }
    return $true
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
            throw "Ownership authority is not owned by the current Windows identity: $Path. It was written from an elevated (Run as administrator) PowerShell; re-run this command from an elevated PowerShell."
        }
        throw "Ownership authority is not owned by the current Windows identity: $Path"
    }
}

function Assert-NoReparseChain([string]$Root, [string]$TargetPath) {
    $NormRoot = Get-NormalizedInstallRoot $Root
    $Cur = Get-NormalizedInstallRoot $TargetPath
    $Cmp = if ([Environment]::OSVersion.Platform -eq [PlatformID]::Win32NT) { [StringComparison]::OrdinalIgnoreCase } else { [StringComparison]::Ordinal }
    while ($true) {
        $Item = Get-Item -LiteralPath $Cur -Force -ErrorAction SilentlyContinue
        if ($null -ne $Item) {
            if (($Item.Attributes -band [IO.FileAttributes]::ReparsePoint) -ne 0) {
                throw "Refusing reparse-point install path: $Cur"
            }
            if (-not $Cur.Equals($TargetPath, $Cmp) -and -not $Item.PSIsContainer) {
                throw "Install path parent is not a directory: $Cur"
            }
        }
        if ($Cur.Equals($NormRoot, $Cmp)) { break }
        $Parent = Split-Path -Parent $Cur
        if ([string]::IsNullOrEmpty($Parent) -or $Parent.Equals($Cur, $Cmp)) { break }
        $Cur = Get-NormalizedInstallRoot $Parent
    }
}

function Find-PythonCandidate([bool]$NeedManaged) {
    $Specs = @()
    $ExplicitPython = -not [string]::IsNullOrWhiteSpace($env:CLAUDE_ADS_PYTHON)
    if ($ExplicitPython) {
        $Specs += ,@($env:CLAUDE_ADS_PYTHON)
    } else {
        $Specs += ,@('py','-3.13'), ,@('py','-3.12'), ,@('py','-3.11'), ,@('python'), ,@('python3')
    }
    $Fallback = $null
    foreach ($S in $Specs) {
        $Cmd = Get-Command $S[0] -ErrorAction SilentlyContinue
        if ($null -eq $Cmd) { continue }
        $Extra = if ($S.Count -gt 1) { $S[1..($S.Count - 1)] } else { @() }
        try { $Out = & $Cmd.Source @Extra -c "import sys; print(f'{sys.implementation.name}|{sys.version_info.major}.{sys.version_info.minor}|{sys.version_info.releaselevel}|{sys.executable}')" 2>$null } catch { continue }
        if ($LASTEXITCODE -ne 0 -or [string]::IsNullOrWhiteSpace($Out)) { continue }
        $Parts = ($Out | Select-Object -Last 1).Trim().Split('|')
        if ($Parts.Count -ne 4) { continue }
        # Pre-release builds (for example 3.11.0rc1) can bundle a pip older than 22.2, which
        # lacks `pip install --report`; only final releases qualify for managed installs.
        if ($Parts[0] -ceq 'cpython' -and $Parts[1] -in @('3.11','3.12','3.13') -and $Parts[2] -ceq 'final') { return $Parts[3] }
        if ($null -eq $Fallback -and $Parts[1] -match '^3\.(9|1[0-9])$') { $Fallback = $Parts[3] }
    }
    if (-not $NeedManaged) {
        if ($ExplicitPython -and $null -eq $Fallback) {
            throw "Configured CLAUDE_ADS_PYTHON is not a valid Python 3.9+ interpreter: $env:CLAUDE_ADS_PYTHON"
        }
        return $Fallback
    }
    if ($ExplicitPython) {
        throw "Configured CLAUDE_ADS_PYTHON is not a verified CPython 3.11, 3.12, or 3.13 interpreter: $env:CLAUDE_ADS_PYTHON"
    }
    throw "No verified CPython 3.11, 3.12, or 3.13 interpreter found. Re-run with -NoDeps."
}

function Main {
    if ($NoDeps -and $DepsOnly) { throw "-NoDeps and -DepsOnly cannot be combined." }
    if ($RefWasSupplied -and -not (Test-GitRef -Value $Ref)) { Write-Host "X Invalid -Ref" -ForegroundColor Red; exit 1 }

    $Paths = Resolve-TargetPaths $Target
    $SkillBase = Get-NormalizedInstallRoot $(if ($SkillDir) { if (-not (Test-InstallPath $SkillDir)) { throw "Invalid -SkillDir" }; Expand-PaidAdsHomePath $SkillDir } else { $Paths.SkillBase })
    $AgentDirResolved = Get-NormalizedInstallRoot $(if ($AgentDir) { if (-not (Test-InstallPath $AgentDir)) { throw "Invalid -AgentDir" }; Expand-PaidAdsHomePath $AgentDir } else { $Paths.AgentDir })

    if ($RepoDir) {
        if (-not (Test-InstallPath $RepoDir)) { throw "Invalid -RepoDir" }
        $Source = 'local'
    }
    if ($Source -eq 'auto') { $Source = if (Test-Path -LiteralPath (Join-Path $PSScriptRoot "plugins\paid-ads\skills\ads\SKILL.md")) { 'local' } else { 'git' } }
    if ($RefWasSupplied -and $Source -ne 'git') { throw "-Ref is only valid with -Source git (resolved source: $Source)." }

    foreach ($Name in @(".paid-ads-$Target.manifest.json", ".claude-ads-$Target.manifest.json", ".claude-ads-$Target.manifest")) {
        $MPath = Join-Path $SkillBase $Name
        $Item = Get-Item -LiteralPath $MPath -Force -ErrorAction SilentlyContinue
        if ($null -ne $Item) {
            if ($Item.PSIsContainer -or (($Item.Attributes -band [IO.FileAttributes]::ReparsePoint) -ne 0)) { throw "Refusing reparse-point install path: $MPath" }
            Assert-CurrentUserOwnedFile $MPath
        }
    }

    $PythonExe = Find-PythonCandidate ((-not $NoDeps) -and ($DepsOnly -or $Paths.AllowPip))
    $RepoUrl = "https://github.com/AgriciDaniel/claude-ads"; $TempDir = ''
    try {
        if ($Source -eq 'local') {
            $SourceDir = if ($RepoDir) { [IO.Path]::GetFullPath((Expand-PaidAdsHomePath $RepoDir)) } else { $PSScriptRoot }
        } else {
            $TempDir = Join-Path ([IO.Path]::GetTempPath()) ("paid-ads-" + [Guid]::NewGuid().ToString("N"))
            New-Item -ItemType Directory -Path $TempDir -Force | Out-Null
            $CloneDir = Join-Path $TempDir "claude-ads"
            if (-not (Get-Command git -ErrorAction SilentlyContinue)) {
                throw "Git is required for -Source git. Install Git or use a verified release archive."
            }
            $PrevEAP = $ErrorActionPreference
            $ErrorActionPreference = "Continue"
            try {
                if ($RefWasSupplied) {
                    Write-Host "Downloading Paid Ads with Git (pinned to git ref $Ref; a git ref is not a checksum-verified release)..."
                    $GitOutput = & git clone --no-checkout $RepoUrl $CloneDir 2>&1; $GitExitCode = $LASTEXITCODE
                    if ($GitExitCode -ne 0) { $GitText = ($GitOutput | Out-String).Trim(); throw "Could not download Paid Ads from $RepoUrl (git exit code $GitExitCode): $GitText`nCheck your internet connection or proxy, or download a release ZIP and run its install.ps1 -Source local.`nNothing was installed." }
                    $PinnedSha = ''
                    foreach ($Candidate in @("${Ref}^{commit}", "refs/remotes/origin/${Ref}^{commit}")) {
                        $Res = (& git -C $CloneDir rev-parse --verify --quiet --end-of-options $Candidate 2>$null | Out-String).Trim()
                        if ($LASTEXITCODE -eq 0 -and $Res -cmatch '\A[0-9a-f]{40}([0-9a-f]{24})?\z') { $PinnedSha = $Res; break }
                    }
                    if (-not $PinnedSha) { throw "Git ref does not resolve to a commit: $Ref. Nothing was installed." }
                    $CheckoutOutput = & git -c advice.detachedHead=false -C $CloneDir checkout --detach --end-of-options $PinnedSha -- 2>&1
                    if ($LASTEXITCODE -ne 0) { throw "Could not check out git ref $Ref ($PinnedSha). Nothing was installed." }
                    $HeadSha = (& git -C $CloneDir rev-parse --verify HEAD 2>$null | Out-String).Trim()
                    if ($HeadSha -cne $PinnedSha) { throw "Checked-out commit does not match $Ref. Nothing was installed." }
                    Write-Host "Pinned git ref: $Ref`nResolved commit: $PinnedSha`nThis is a git ref, not a checksum-verified release, and it is not signed."
                } else {
                    Write-Host "Downloading Paid Ads with Git (default branch HEAD, unpinned, not a verified release)..."
                    $GitOutput = & git clone --depth 1 $RepoUrl $CloneDir 2>&1; $GitExitCode = $LASTEXITCODE
                    if ($GitExitCode -ne 0) { $GitText = ($GitOutput | Out-String).Trim(); throw "Could not download Paid Ads from $RepoUrl (git exit code $GitExitCode): $GitText`nCheck your internet connection or proxy, or download a release ZIP and run its install.ps1 -Source local.`nNothing was installed." }
                }
            } finally {
                $ErrorActionPreference = $PrevEAP
            }
            $SourceDir = $CloneDir
        }

        $Manage = Join-Path $SourceDir "plugins\paid-ads\scripts\manage_install.py"
        if (-not (Test-Path -LiteralPath $Manage)) { $Manage = Join-Path $PSScriptRoot "plugins\paid-ads\scripts\manage_install.py" }
        if ($PythonExe -and (Test-Path -LiteralPath $Manage)) {
            $PyArgs = @($Manage, "--target", $Target, "--source-dir", $SourceDir, "--python", $PythonExe)
            if ($SkillDir) { $PyArgs += @("--skill-dir", (Get-ManageInstallDirArg $SkillDir $SkillBase)) }
            if ($AgentDir) { $PyArgs += @("--agent-dir", (Get-ManageInstallDirArg $AgentDir $AgentDirResolved)) }
            if ($NoDeps) { $PyArgs += "--no-deps" }; if ($DepsOnly) { $PyArgs += "--deps-only" }; if ($DryRun) { $PyArgs += "--dry-run" }
            & $PythonExe @PyArgs; if ($LASTEXITCODE -ne 0) { exit $LASTEXITCODE }; return
        }
        if (-not $NoDeps) {
            if (-not $PythonExe) { throw "Python 3.9+ is required to run manage_install.py." }
            throw "manage_install.py not found in $SourceDir or $PSScriptRoot."
        }
        $PluginRoot = Join-Path $SourceDir "plugins\paid-ads"
        if (-not (Test-Path -LiteralPath (Join-Path $PluginRoot "skills\ads\SKILL.md"))) { $PluginRoot = $SourceDir }
        foreach ($RootCheck in @($SkillBase, $AgentDirResolved)) {
            $RootItem = Get-Item -LiteralPath $RootCheck -Force -ErrorAction SilentlyContinue
            if ($null -ne $RootItem) {
                if (($RootItem.Attributes -band [IO.FileAttributes]::ReparsePoint) -ne 0) {
                    throw "Refusing reparse-point install path: $RootCheck"
                }
                if (-not $RootItem.PSIsContainer) {
                    throw "Install root is not a directory: $RootCheck"
                }
            }
        }
        foreach ($MName in @(".paid-ads-$Target.manifest.json", ".claude-ads-$Target.manifest.json", ".claude-ads-$Target.manifest")) {
            if (Test-Path -LiteralPath (Join-Path $SkillBase $MName)) {
                throw "Python 3.9+ is required to verify existing ownership manifest before upgrading."
            }
        }
        $SkillsSrc = Join-Path $PluginRoot "skills"
        $SkillsPrefix = $SkillsSrc.TrimEnd([char[]]@('\','/')) + [IO.Path]::DirectorySeparatorChar
        $SkillFiles = @(Get-ChildItem -LiteralPath $SkillsSrc -Recurse -File)
        foreach ($File in $SkillFiles) {
            if (($File.Attributes -band [IO.FileAttributes]::ReparsePoint) -ne 0) {
                throw "Refusing reparse-point source file: $($File.FullName)"
            }
            $Rel = $File.FullName.Substring($SkillsPrefix.Length)
            $Dest = Join-Path $SkillBase $Rel
            Assert-NoReparseChain $SkillBase $Dest
            if (Test-Path -LiteralPath $Dest) { throw "Refusing to overwrite unowned file: $Dest" }
        }
        $AgentsSrc = Join-Path $PluginRoot "agents"
        $AgentFiles = @()
        if (Test-Path -LiteralPath $AgentsSrc) {
            $AgentFiles = @(Get-ChildItem -LiteralPath $AgentsSrc -Filter "*.md" -File)
            foreach ($AgentFile in $AgentFiles) {
                if (($AgentFile.Attributes -band [IO.FileAttributes]::ReparsePoint) -ne 0) {
                    throw "Refusing reparse-point source file: $($AgentFile.FullName)"
                }
                $Dest = Join-Path $AgentDirResolved $AgentFile.Name
                Assert-NoReparseChain $AgentDirResolved $Dest
                if (Test-Path -LiteralPath $Dest) { throw "Refusing to overwrite unowned file: $Dest" }
            }
        }
        if ($DryRun) {
            Write-Host "[dry-run] Would install Paid Ads portable skills to $SkillBase and $AgentDirResolved (-NoDeps fallback)."
            return
        }
        New-Item -ItemType Directory -Path $SkillBase, $AgentDirResolved -Force | Out-Null
        foreach ($File in $SkillFiles) {
            $Rel = $File.FullName.Substring($SkillsPrefix.Length)
            $Dest = Join-Path $SkillBase $Rel
            Assert-NoReparseChain $SkillBase $Dest
            $DestParent = Split-Path -Parent $Dest
            New-Item -ItemType Directory -Path $DestParent -Force | Out-Null
            Copy-Item -LiteralPath $File.FullName -Destination $Dest -Force
        }
        foreach ($AgentFile in $AgentFiles) {
            $Dest = Join-Path $AgentDirResolved $AgentFile.Name
            Assert-NoReparseChain $AgentDirResolved $Dest
            Copy-Item -LiteralPath $AgentFile.FullName -Destination $Dest -Force
        }
        Write-Warning "Installed without Python (-NoDeps fallback); no ownership manifest was written. Remove files manually before upgrading or uninstalling."
        Write-Host "Paid Ads portable skills installed without Python (-NoDeps fallback)."
    } finally {
        if ($TempDir -and (Test-Path -LiteralPath $TempDir)) { Remove-Item -LiteralPath $TempDir -Recurse -Force }
    }
}

Main
