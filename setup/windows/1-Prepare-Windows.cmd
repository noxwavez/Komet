@echo off
rem Starts 1-Prepare-Windows.ps1 as administrator. Windows asks for permission first (User Account Control).
rem The execution policy is set for this one window only; the laptop's own setting is not changed.
setlocal
title KOMET setup: prepare Windows
set "KOMET_PS1=%~dp01-Prepare-Windows.ps1"
if not exist "%KOMET_PS1%" (
  echo The file 1-Prepare-Windows.ps1 is not beside this one.
  echo If you opened this from inside the ZIP: close it, right-click the ZIP, choose "Extract All",
  echo and start this file again from the extracted folder.
  pause
  exit /b 1
)
echo Windows now asks whether this may make changes to your device. Choose Yes.
echo Nothing is changed until you have read a step and typed yes to it.
"%SystemRoot%\System32\WindowsPowerShell\v1.0\powershell.exe" -NoProfile -Command "Start-Process -FilePath \"$env:SystemRoot\System32\WindowsPowerShell\v1.0\powershell.exe\" -Verb RunAs -ArgumentList ('-NoProfile -ExecutionPolicy Bypass -File \"{0}\"' -f $env:KOMET_PS1)"
if errorlevel 1 (
  echo It was not started. If you chose No, start this file again and choose Yes.
  pause
  exit /b 1
)
