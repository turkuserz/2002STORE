# Start 2002store Ticket Tool + Cloudflare Tunnel (HTTPS)
$ErrorActionPreference = "Stop"
Set-Location $PSScriptRoot

if (-not (Get-Command cloudflared -ErrorAction SilentlyContinue)) {
    Write-Host "[2002store] cloudflared not found. Installing via winget..." -ForegroundColor Yellow
    winget install --id Cloudflare.cloudflared -e --accept-package-agreements --accept-source-agreements
}

Write-Host "[2002store] Starting 2002store Web Dashboard + Discord Bot on port 8000..." -ForegroundColor Cyan
Start-Process -FilePath ".\venv\Scripts\python.exe" -ArgumentList "main.py" -NoNewWindow

Start-Sleep -Seconds 2
Write-Host "[2002store] Starting Cloudflare Tunnel to http://localhost:8000 ..." -ForegroundColor Green
Write-Host "[2002store] For your custom domain on https://dash.cloudflare.com/, go to Zero Trust -> Networks -> Tunnels and point it to http://localhost:8000" -ForegroundColor Gray
cloudflared tunnel --url http://localhost:8000
