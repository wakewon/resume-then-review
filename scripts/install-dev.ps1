# Run from the checkout, or pass -Repo when bootstrapping from a previous version.
[CmdletBinding()]
param(
    [string]$Repo,
    [string]$Remote,
    [string]$Prefix = (Join-Path $HOME '.local')
)

$ErrorActionPreference = 'Stop'
# Not a default above: Windows PowerShell 5.1 started with -File leaves $PSScriptRoot empty there.
if (-not $Repo) { $Repo = Split-Path -Parent $PSScriptRoot }
$branch = 'wip/0.5.0'

function Invoke-RepoGit {
    & git @args
    if ($LASTEXITCODE -ne 0) { throw "Git failed ($LASTEXITCODE): git $args" }
}

function Assert-CleanCheckout {
    if (Invoke-RepoGit status --porcelain --untracked-files=normal) {
        throw 'Save or stash local changes, including untracked files, before updating.'
    }
}

Push-Location -LiteralPath $Repo
try {
    if (Invoke-RepoGit rev-parse --show-prefix) { throw 'Run from the root of the checkout.' }
    Assert-CleanCheckout
    $remotes = @(Invoke-RepoGit remote)
    if (-not $Remote) {
        $known = @($remotes | Where-Object { $_ -in 'origin', 'NAS' })
        if ($known.Count -ne 1) { throw 'Choose one configured Git remote with -Remote NAME.' }
        $Remote = $known[0]
    }
    if ($Remote.StartsWith('-') -or $Remote -cnotin $remotes) { throw 'Unknown Git remote.' }
    $code = (Get-Command code -CommandType Application -ErrorAction Stop | Select-Object -First 1).Source
    $python = Get-Command py.exe -CommandType Application -ErrorAction SilentlyContinue | Select-Object -First 1
    $flags = @('-E', '-s', '-X', 'utf8')
    if ($python) { $flags = @('-3') + $flags }
    else { $python = Get-Command python.exe -CommandType Application -ErrorAction Stop | Select-Object -First 1 }
    & $python.Source @flags -c 'import sys; sys.exit(0 if sys.version_info >= (3,10) and sys.prefix == sys.base_prefix else 1)'
    if ($LASTEXITCODE -ne 0) { throw 'Use Python 3.10 or newer outside a virtual environment.' }

    $tracking = "refs/remotes/$Remote/$branch"
    Invoke-RepoGit fetch --no-tags $Remote "refs/heads/${branch}:$tracking"
    $tip = Invoke-RepoGit rev-parse --verify "$tracking^{commit}"
    if (Invoke-RepoGit branch --list $branch) {
        & git merge-base --is-ancestor "refs/heads/$branch" $tip
        if ($LASTEXITCODE -ne 0) { throw "Local $branch has unique commits. Resolve the branch manually." }
        Invoke-RepoGit checkout --no-overwrite-ignore $branch
        Invoke-RepoGit merge --ff-only --no-overwrite-ignore $tip
    } else {
        Invoke-RepoGit checkout --no-overwrite-ignore -b $branch $tip
    }
    if ((Invoke-RepoGit rev-parse HEAD) -cne $tip -or (Invoke-RepoGit branch --show-current) -cne $branch) {
        throw 'The checked out branch no longer matches the fetched commit.'
    }
    Assert-CleanCheckout

    & $python.Source @flags -m unittest test_regressions.Paths.test_windows_native_paths_and_hook_json test_run.Hooks.test_installed_command test_windows.Processes.test_stop_ends_a_grandchild_without_a_living_parent
    if ($LASTEXITCODE -ne 0) { throw 'Hook stdin, native client path or process clean-up self-test failed.' }
    $version = (Get-Content -Raw -Encoding UTF8 -LiteralPath 'vscode/package.json' | ConvertFrom-Json).version
    $vsix = Join-Path $PWD.Path "local_assets/resume-then-review-$version.vsix"
    & $python.Source @flags build_vsix.py $vsix
    if ($LASTEXITCODE -ne 0) { throw 'VSIX build failed.' }
    & $python.Source @flags install.py --prefix $Prefix
    if ($LASTEXITCODE -ne 0) { throw 'CLI installation failed.' }
    & $code --install-extension $vsix --force
    if ($LASTEXITCODE -ne 0) { throw 'CLI updated, but VSIX installation failed.' }
    $installed = & $code --list-extensions --show-versions
    if ($LASTEXITCODE -ne 0 -or "session-watch-local.session-watch@$version" -notin $installed) {
        throw 'VS Code did not report the expected version.'
    }
    Write-Host "Installed $version from $Remote/$branch at $tip. Reload the VS Code window."
} finally {
    Pop-Location
}
