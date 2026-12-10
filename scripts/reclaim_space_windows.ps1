# Windows-side vhdx space reclamation for WSL2.
# RUN THIS IN AN ADMINISTRATOR PowerShell ON WINDOWS - not inside WSL.
#
# It (1) shuts WSL down, (2) enables sparse mode so freed space auto-returns to
# C: in future (one-time), and (3) compacts the ext4.vhdx to reclaim the space
# already freed inside WSL (e.g. by scripts/reclaim_space.sh).
#
# Close VSCode / all WSL terminals first, or the vhdx stays locked ("in use").
#
# Usage:  powershell -ExecutionPolicy Bypass -File reclaim_space_windows.ps1

Write-Host "== Shutting down WSL ==" -ForegroundColor Cyan
wsl --shutdown
Start-Sleep -Seconds 4
wsl --list --running

# Identify the distro (first installed) and its vhdx.
$distro = (wsl --list --quiet | Where-Object { $_ -and $_.Trim() } | Select-Object -First 1).Trim()
Write-Host "Distro: $distro"

# One-time: make the virtual disk sparse so freed blocks return to C: automatically.
Write-Host "== Enabling sparse vhdx (one-time) ==" -ForegroundColor Cyan
wsl --manage $distro --set-sparse true

# Locate the ext4.vhdx.
$vhdx = (Get-ChildItem -Path $env:LOCALAPPDATA\Packages -Recurse -Filter ext4.vhdx `
          -ErrorAction SilentlyContinue | Select-Object -First 1).FullName
if (-not $vhdx) { Write-Error "ext4.vhdx not found under $env:LOCALAPPDATA\Packages"; exit 1 }
Write-Host "vhdx: $vhdx"
$before = (Get-Item $vhdx).Length / 1GB
Write-Host ("vhdx size before: {0:N1} GB" -f $before)

# Compact. Prefer Optimize-VHD (Hyper-V); fall back to diskpart.
Write-Host "== Compacting vhdx ==" -ForegroundColor Cyan
if (Get-Command Optimize-VHD -ErrorAction SilentlyContinue) {
  Optimize-VHD -Path $vhdx -Mode Full
} else {
  $script = @"
select vdisk file="$vhdx"
attach vdisk readonly
compact vdisk
detach vdisk
exit
"@
  $script | diskpart
}

$after = (Get-Item $vhdx).Length / 1GB
Write-Host ("vhdx size after:  {0:N1} GB  (reclaimed {1:N1} GB)" -f $after, ($before - $after)) -ForegroundColor Green
Write-Host "Done. Reopen VSCode / WSL and continue." -ForegroundColor Green
