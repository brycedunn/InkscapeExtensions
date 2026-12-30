# Installs into the per-user Inkscape extensions folder (no admin needed).
#   .\install.ps1                 crosshatch fill + offset series
#   .\install.ps1 -Silhouette     also inkscape-silhouette with the Cameo 5 Alpha changes
param([switch]$Silhouette)
$ErrorActionPreference = "Stop"
$dest = Join-Path $env:APPDATA "inkscape\extensions"
New-Item -ItemType Directory -Force -Path $dest | Out-Null
Copy-Item (Join-Path $PSScriptRoot "extensions\*") $dest -Force

if ($Silhouette) {
    $sha = "740fbf528654f1b64852d07e6ac717c0e80383d5"
    $tmp = Join-Path $env:TEMP ("silhouette-" + [guid]::NewGuid())
    New-Item -ItemType Directory -Path $tmp | Out-Null
    Invoke-WebRequest "https://github.com/fablabnbg/inkscape-silhouette/archive/$sha.zip" -OutFile "$tmp\up.zip" -UseBasicParsing
    Expand-Archive "$tmp\up.zip" $tmp
    $src = Join-Path $tmp "inkscape-silhouette-$sha"
    foreach ($n in "sendto_silhouette.*", "silhouette_multi.*", "render_silhouette_regmarks.*", "silhouette") {
        Copy-Item (Join-Path $src $n) $dest -Recurse -Force
    }
    Copy-Item (Join-Path $PSScriptRoot "cameo5-alpha\files\silhouette\*") (Join-Path $dest "silhouette") -Force
    Remove-Item $tmp -Recurse -Force
}
Write-Host "Installed to $dest. Restart Inkscape."
