@echo off
setlocal
echo Requesting Administrator permission to allow DirectKinect Phone Camera (TCP 8766) through Windows Firewall...
powershell -NoProfile -ExecutionPolicy Bypass -Command ^
  "$venvPy = '%~dp0.venv\Scripts\python.exe'; " ^
  "$venvPyw = '%~dp0.venv\Scripts\pythonw.exe'; " ^
  "$cmd = \"Remove-NetFirewallRule -DisplayName 'DirectKinect*' -ErrorAction SilentlyContinue; " ^
  "New-NetFirewallRule -DisplayName 'DirectKinect Phone Camera (TCP 8766)' -Direction Inbound -Action Allow -Protocol TCP -LocalPort 8766 -Profile Any | Out-Null; " ^
  "Get-NetFirewallRule -Direction Inbound -Action Block -ErrorAction SilentlyContinue | Where-Object { `$_.DisplayName -match 'python' } | Remove-NetFirewallRule -ErrorAction SilentlyContinue; " ^
  "New-NetFirewallRule -DisplayName 'DirectKinect App (pythonw)' -Direction Inbound -Action Allow -Program '$venvPyw' -Profile Any | Out-Null; " ^
  "New-NetFirewallRule -DisplayName 'DirectKinect App (python)' -Direction Inbound -Action Allow -Program '$venvPy' -Profile Any | Out-Null\"; " ^
  "Start-Process powershell -Verb RunAs -Wait -ArgumentList '-NoProfile','-ExecutionPolicy','Bypass','-Command',$cmd"
echo Done! You can now open the Phone Camera HTTPS URL shown in DirectKinect.
pause
