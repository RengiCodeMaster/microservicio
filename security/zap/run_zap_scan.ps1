param(
    [ValidateSet("before", "after")]
    [string]$Phase = "after",
    [string]$TargetUrl = "",
    [string]$OpenApiFile = "openapi.yaml"
)

$ErrorActionPreference = "Stop"

if (-not $TargetUrl) {
    if ($Phase -eq "before") {
        $TargetUrl = "http://host.docker.internal:8000"
    } else {
        $TargetUrl = "http://host.docker.internal:8080"
    }
}

$RepoRoot = (Resolve-Path (Join-Path $PSScriptRoot "..\..")).Path
$ReportsDir = Join-Path $RepoRoot "security\reports"
New-Item -ItemType Directory -Force -Path $ReportsDir | Out-Null

$HtmlReport = "zap_${Phase}_report.html"
$JsonReport = "zap_${Phase}_report.json"

Write-Host "Ejecutando OWASP ZAP API Scan ($Phase) contra $TargetUrl usando $OpenApiFile..."

docker run --rm `
    -v "${RepoRoot}:/zap/wrk:rw" `
    -t ghcr.io/zaproxy/zaproxy:stable `
    zap-api-scan.py `
    -t "/zap/wrk/${OpenApiFile}" `
    -f openapi `
    -O "$TargetUrl" `
    -r "security/reports/${HtmlReport}" `
    -J "security/reports/${JsonReport}" `
    -I

Write-Host "Reportes generados en:"
Write-Host " - $ReportsDir\$HtmlReport"
Write-Host " - $ReportsDir\$JsonReport"
