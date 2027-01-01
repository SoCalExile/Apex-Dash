<#
.SYNOPSIS
  Build and publish an Apex Dash release in one command.

.EXAMPLE
  powershell -ExecutionPolicy Bypass -File tools\release.ps1 -Version 0.5.1-beta -Prerelease -NotesFile notes.md

.EXAMPLE
  powershell -ExecutionPolicy Bypass -File tools\release.ps1 -Version 0.5.1-beta -DryRun
  (does every check and builds the zip, but does not commit, push or publish)

What it does:
  1. Makes sure main is checked out and brings in the dev branch (fast-forward, or a merge).
  2. Refuses if there are uncommitted changes, or if any shipped file is a personal settings file,
     backup or log, or contains a Discord webhook URL, token or key.
  3. Writes VERSION, commits it, tags v<Version> and pushes main and the tag.
  4. Builds Apex-Dash-Playtest.zip with git archive (top folder Apex-Dash/, tracked files only)
     and scans the zip again.
  5. Creates the GitHub Release with gh (always as Latest, never a pre-release) and attaches the zip
     and, if it was built, dist\Apex-Dash-Setup.exe. Then prints the release URL.
Star Citizen and the running Dash are never touched.
#>
[CmdletBinding()]
param(
    [Parameter(Mandatory = $true)][string]$Version,
    [switch]$Prerelease,
    [string]$NotesFile = "",
    [switch]$DryRun
)

$ErrorActionPreference = "Continue"  # native git/gh write progress to stderr; failures are checked via $LASTEXITCODE
$Root = Split-Path -Parent (Split-Path -Parent $MyInvocation.MyCommand.Path)
Set-Location $Root
$Gh = "gh"
if (-not (Get-Command gh -ErrorAction SilentlyContinue)) {
    $cand = "C:\Program Files\GitHub CLI\gh.exe"
    if (Test-Path $cand) { $Gh = $cand } else { throw "GitHub CLI (gh) was not found." }
}
$Py = Join-Path $Root ".venv\Scripts\python.exe"
if (-not (Test-Path $Py)) {
    $Py = $null
    foreach ($c in @("py", "python", "python3")) {
        if (Get-Command $c -ErrorAction SilentlyContinue) { $Py = $c; break }
    }
    if (-not $Py) { throw "Python was not found (needed for the safety scan)." }
}

function Step($msg) { Write-Host "" ; Write-Host "== $msg" -ForegroundColor Cyan }
function Fail($msg) { Write-Host "" ; Write-Host "RELEASE STOPPED: $msg" -ForegroundColor Red ; exit 1 }
function Invoke-GitRepo {
    $prevEap = $ErrorActionPreference; $ErrorActionPreference = 'Continue'
    $out = & git @args 2>&1 | ForEach-Object { "$_" }
    $ErrorActionPreference = $prevEap
    if ($LASTEXITCODE -ne 0) { Fail ("git " + ($args -join " ") + " failed:`n" + ($out -join "`n")) }
    return $out
}

$Version = $Version.Trim().TrimStart("v", "V")
if ($Version -notmatch '^\d+(\.\d+)*(-[0-9A-Za-z.]+)?$') { Fail "Version '$Version' should look like 0.5.1-beta." }
$Tag = "v$Version"

Step "Checking the repository"
$branch = (Invoke-GitRepo rev-parse --abbrev-ref HEAD).Trim()
$dirty = @(& git status --porcelain --untracked-files=no)
if ($dirty.Count -gt 0) {
    $dirty | ForEach-Object { Write-Host "   $_" }
    Fail "There are uncommitted changes to tracked files. Commit them on dev first."
}
if ($branch -ne "main" -and $branch -ne "dev") { Fail "You are on branch '$branch'. Switch to dev or main first." }
& git rev-parse -q --verify "refs/tags/$Tag" *> $null
if ($LASTEXITCODE -eq 0) { Fail "Tag $Tag already exists. Pick a new version number." }
if ($NotesFile -and -not (Test-Path $NotesFile)) { Fail "Notes file '$NotesFile' was not found." }

Step "Updating main from GitHub and bringing in dev"
Invoke-GitRepo fetch origin --tags | Out-Null
if ($DryRun) {
    Write-Host "   Dry run: staying on '$branch' and not changing branches."
} else {
    if ($branch -ne "main") { Invoke-GitRepo checkout main | Out-Null }
    & git merge --ff-only origin/main 2>&1 | Out-Null
    if ($LASTEXITCODE -ne 0) { Fail "Local main and GitHub main have different changes. Sort that out first." }
    & git rev-parse -q --verify dev *> $null
    if ($LASTEXITCODE -eq 0) {
        $ahead = [int](& git rev-list --count "main..dev")
        if ($ahead -gt 0) {
            Write-Host "   Merging dev ($ahead commit(s)) into main."
            & git merge --no-edit dev 2>&1 | Out-Null
            if ($LASTEXITCODE -ne 0) { & git merge --abort; Fail "dev could not be merged into main automatically (conflict). Nothing was released." }
        } else { Write-Host "   dev has nothing new." }
    }
}

Step "Scanning the files that will ship"
& $Py (Join-Path $Root "tools\release_check.py") repo --root $Root
if ($LASTEXITCODE -ne 0) { Fail "The scan found files or text that must not be published (see above)." }

Step "Setting VERSION to $Version"
$oldVersion = ""
if (Test-Path (Join-Path $Root "VERSION")) { $oldVersion = (Get-Content (Join-Path $Root "VERSION") -TotalCount 1).Trim() }
if ($DryRun) {
    Write-Host "   Dry run: VERSION stays '$oldVersion'."
} else {
    [IO.File]::WriteAllText((Join-Path $Root "VERSION"), "$Version`n")
    & git add VERSION
    & git diff --cached --quiet
    if ($LASTEXITCODE -ne 0) { Invoke-GitRepo commit -m "Release ${Tag}: set VERSION to $Version" | Out-Null }
}

Step "Building Apex-Dash-Playtest.zip"
$OutDir = Join-Path $Root "dist"
New-Item -ItemType Directory -Force -Path $OutDir | Out-Null
$Zip = Join-Path $OutDir "Apex-Dash-Playtest.zip"
if (Test-Path $Zip) { Remove-Item $Zip }
$ref = "HEAD"
if ($DryRun) {
    # include the working tree VERSION as it would be, by archiving HEAD (VERSION unchanged in dry run)
    Write-Host "   Dry run: building from the current commit."
}
# tests/ and the maps/**/*.json files stay in git but are not shipped, as in the v0.5 zip
Invoke-GitRepo archive --format=zip --prefix=Apex-Dash/ -o $Zip $ref -- . ":(exclude)tests" ":(exclude)maps/**/*.json" | Out-Null
& $Py (Join-Path $Root "tools\release_check.py") zip $Zip
if ($LASTEXITCODE -ne 0) { Fail "The zip scan failed (see above). Nothing was published." }
Write-Host "   Built $Zip"

if ($DryRun) {
    Write-Host "" ; Write-Host "Dry run finished. Nothing was committed, pushed or published." -ForegroundColor Green
    exit 0
}

Step "Pushing main and tag $Tag"
Invoke-GitRepo tag -a $Tag -m "Apex Dash $Tag" | Out-Null
Invoke-GitRepo push origin main | Out-Null
Invoke-GitRepo push origin $Tag | Out-Null

Step "Creating the GitHub Release"
# Every release starts with a link to the install steps, unless the notes already have it.
$InstallLine = "New here? Follow the Install steps: https://github.com/SoCalExile/Apex-Dash#install-5-minutes"
$TempNotes = $null
$notes = @()
if ($NotesFile) {
    $existing = [IO.File]::ReadAllText((Resolve-Path $NotesFile).Path, [Text.Encoding]::UTF8)
    if ($existing.Contains($InstallLine)) {
        $notes = @("--notes-file", $NotesFile)
    } else {
        $TempNotes = Join-Path ([IO.Path]::GetTempPath()) ("apex-release-notes-" + [guid]::NewGuid().ToString() + ".md")
        $body = $existing.TrimStart([char]0xFEFF)
        [IO.File]::WriteAllText($TempNotes, $InstallLine + "`n`n" + $body, (New-Object Text.UTF8Encoding($false)))
        $notes = @("--notes-file", $TempNotes)
    }
} else {
    # --notes is prepended to the automatically generated notes
    $notes = @("--notes", $InstallLine, "--generate-notes")
}
# Releases are always published as Latest, never as a pre-release (a pre-release does not get the Latest badge).
if ($Prerelease) { Write-Host "   -Prerelease is ignored: releases are always published as Latest." -ForegroundColor Yellow }
$assets = @($Zip)
$Setup = Join-Path $OutDir "Apex-Dash-Setup.exe"
$SetupAttached = $false
if (Test-Path -LiteralPath $Setup) {
    $assets += $Setup
    $SetupAttached = $true
    Write-Host "   Attaching $Setup"
} else {
    Write-Host "   No dist\Apex-Dash-Setup.exe found. Build it with: python tools\build_installer.py" -ForegroundColor Yellow
    Write-Host "   or let the GitHub Actions 'Build installer' workflow attach it after the release is published."
}
$url = & $Gh release create $Tag @assets --title "Apex Dash $Tag" @notes --latest 2>&1
if ($TempNotes -and (Test-Path $TempNotes)) { Remove-Item $TempNotes -ErrorAction SilentlyContinue }
if ($LASTEXITCODE -ne 0) { Fail ("gh release create failed:`n" + ($url -join "`n")) }
# gh can create the release and still drop an asset. Confirm Apex-Dash-Setup.exe is actually attached.
if ($SetupAttached) {
    $listed = & $Gh release view $Tag --json assets --jq ".assets[].name" 2>&1
    $names = @($listed | ForEach-Object { "$_".Trim() } | Where-Object { $_ })
    if ($names -notcontains "Apex-Dash-Setup.exe") {
        Write-Host "   Setup.exe was not on the release after create; uploading Apex-Dash-Setup.exe"
        & $Gh release upload $Tag $Setup --clobber
        if ($LASTEXITCODE -ne 0) { Fail "Could not attach Apex-Dash-Setup.exe to $Tag." }
        $listed = & $Gh release view $Tag --json assets --jq ".assets[].name" 2>&1
        $names = @($listed | ForEach-Object { "$_".Trim() } | Where-Object { $_ })
        if ($names -notcontains "Apex-Dash-Setup.exe") { Fail "Apex-Dash-Setup.exe is still missing from $Tag." }
    }
    Write-Host "   Apex-Dash-Setup.exe is attached to $Tag"
}

Step "Bringing the release back into dev"
& git rev-parse -q --verify dev *> $null
if ($LASTEXITCODE -eq 0) {
    & git checkout dev 2>&1 | Out-Null
    & git merge --ff-only main 2>&1 | Out-Null
    if ($LASTEXITCODE -eq 0) { & git push origin dev 2>&1 | Out-Null } else { Write-Host "   dev could not fast-forward to main; merge main into dev by hand." }
}

Write-Host ""
Write-Host "Released $Tag" -ForegroundColor Green
Write-Host ($url | Select-Object -Last 1)
