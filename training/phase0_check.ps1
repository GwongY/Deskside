# Phase 0, last step, on the Windows PC: load the smoke adapter in llama-server b13098 and check switching.
# docs/LOYAL_UPGRADES_SPEC.md section 7.1. Run from the repo root in PowerShell:
#   .\training\phase0_check.ps1 -Adapter C:\AI\models\deadline-lora-smoke.gguf
# Uses only 127.0.0.1. Stops the server it started when done.
param(
    [Parameter(Mandatory = $true)][string]$Adapter,
    [string]$Base = "C:\AI\models\Nanbeige4.3-3B-Q4_K_M.gguf",
    [string]$Server = "C:\AI\llama.cpp\b13098\llama-server.exe",
    [string]$Data = "training\data_experts\deadline\test.jsonl",
    [int]$Port = 8090
)
$ErrorActionPreference = "Stop"
foreach ($f in @($Adapter, $Base, $Server, $Data)) {
    if (-not (Test-Path $f)) { throw "Not found: $f" }
}
$serverArgs = @("-m", $Base, "--lora", $Adapter, "--lora-init-without-apply", "--host", "127.0.0.1",
          "--port", "$Port", "--ctx-size", "8192", "--jinja", "-ngl", "99")
$proc = Start-Process -FilePath $Server -ArgumentList $serverArgs -PassThru -WindowStyle Hidden
try {
    $ready = $false
    for ($i = 0; $i -lt 60; $i++) {
        Start-Sleep -Seconds 2
        try { Invoke-RestMethod "http://127.0.0.1:$Port/health" | Out-Null; $ready = $true; break } catch {}
    }
    if (-not $ready) { throw "llama-server did not come up on port $Port" }
    .venv\Scripts\python training\check_lora_server.py --url "http://127.0.0.1:$Port" --data $Data
    if ($LASTEXITCODE -ne 0) { Write-Host "Switching not shown. Fallback: one merged GGUF per expert (spec 7.1)." }
} finally {
    Stop-Process -Id $proc.Id -ErrorAction SilentlyContinue
}
