@echo off
setlocal
rem PowerShell 7 (pwsh) when installed, otherwise Windows PowerShell 5.1 (not tested; it hung
rem before 00 PREFLIGHT until 2026-10-26). Install PowerShell 7: winget install --id Microsoft.PowerShell --source winget
set "CTI_PS=pwsh.exe"
where pwsh.exe >nul 2>nul || set "CTI_PS="
if not defined CTI_PS if exist "%ProgramFiles%\PowerShell\7\pwsh.exe" set "CTI_PS=%ProgramFiles%\PowerShell\7\pwsh.exe"
if not defined CTI_PS (
  echo PowerShell 7 ^(pwsh^) not found: starting Windows PowerShell 5.1, which is not tested for this pipeline.
  echo Install PowerShell 7: winget install --id Microsoft.PowerShell --source winget
  set "CTI_PS=powershell.exe"
)
"%CTI_PS%" -NoProfile -ExecutionPolicy Bypass -File "%~dp0RUN_CTIpedia_FULL_ONECLICK_EX569.ps1"
pause
