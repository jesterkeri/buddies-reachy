# #93 — set the Railway SECRET env for the buddies demo backend, PowerShell
# version (use this where `bash` is WSL and lacks node, so railway fails there).
# Prints only key NAMES + a count; secret VALUES are never printed.
#
#   powershell -ExecutionPolicy Bypass -File scripts\railway-set-secrets.ps1
#
# Run from the repo root. Sets a FRESH BUDDIES_AUTH_SECRET + every OG_* line from
# backend\.env. Non-secret vars are already set; BUDDIES_PUBLIC_ORIGIN is set
# later (the Vercel URL).

# Link THIS session/dir to the project (IDs identify the project; not secret).
railway link -p caf35143-f8ba-4348-8105-3e0ecb3041ff -e 7af6ae94-fcaa-40be-855b-ada0d9dcb6f9 -s d6d5e0e8-c3f2-4986-bd95-3aad23ccbfc8

Write-Host ""
Write-Host "Railway target:"
railway status

# 1) Fresh 32-byte auth secret (crypto RNG); value never printed.
$rng = [System.Security.Cryptography.RandomNumberGenerator]::Create()
$bytes = New-Object byte[] 32
$rng.GetBytes($bytes)
$secret = ($bytes | ForEach-Object { $_.ToString('x2') }) -join ''
railway variables --skip-deploys --set "BUDDIES_AUTH_SECRET=$secret" | Out-Null
$secret = $null
Write-Host "set BUDDIES_AUTH_SECRET   (fresh, 32 bytes)"

# 2) 0G provider creds from backend\.env (every OG_* line); values not printed.
if (-not (Test-Path "backend\.env")) {
    Write-Host "ERROR: backend\.env not found - run from the repo root."
    exit 1
}
$count = 0
foreach ($line in (Get-Content "backend\.env")) {
    $l = $line.TrimEnd("`r")
    if ($l -match '^(OG_[^=]+)=(.*)$') {
        $key = $matches[1]
        $val = $matches[2]
        if ($val.StartsWith('"') -and $val.EndsWith('"')) { $val = $val.Trim('"') }
        elseif ($val.StartsWith("'") -and $val.EndsWith("'")) { $val = $val.Trim("'") }
        railway variables --skip-deploys --set "$key=$val" | Out-Null
        $count++
        Write-Host "set $key"
    }
}
Write-Host ""
Write-Host "Done: BUDDIES_AUTH_SECRET + $count OG_* vars set on Railway (values not printed)."
if ($count -eq 0) { Write-Host "WARNING: 0 OG_* vars found in backend\.env - check the file." }
Write-Host "Next: tell Claude 'done' to deploy."
