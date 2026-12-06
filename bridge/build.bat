@echo off
setlocal
powershell -NoProfile -ExecutionPolicy Bypass -Command ^
  "$msvc = (Get-ChildItem 'C:\Program Files (x86)\Microsoft Visual Studio\2022\BuildTools\VC\Tools\MSVC' | Sort-Object Name -Descending | Select-Object -First 1).FullName; " ^
  "$sdk = (Get-ChildItem 'C:\Program Files (x86)\Windows Kits\10\Include' | Sort-Object Name -Descending | Select-Object -First 1).Name; " ^
  "$env:PATH = \"$msvc\bin\Hostx64\x64;$env:PATH\"; " ^
  "$env:INCLUDE = \"$msvc\include;C:\Program Files (x86)\Windows Kits\10\Include\$sdk\ucrt;C:\Program Files (x86)\Windows Kits\10\Include\$sdk\um;C:\Program Files (x86)\Windows Kits\10\Include\$sdk\shared\"; " ^
  "$env:LIB = \"$msvc\lib\x64;C:\Program Files (x86)\Windows Kits\10\Lib\$sdk\ucrt\x64;C:\Program Files (x86)\Windows Kits\10\Lib\$sdk\um\x64\"; " ^
  "Set-Location '%~dp0'; " ^
  "& cl /nologo /O2 /LD /EHsc /MT Kinect10.cpp /link /DEF:Kinect10.def /OUT:Kinect10.dll oleaut32.lib kernel32.lib; " ^
  "if ($LASTEXITCODE -ne 0) { exit $LASTEXITCODE }; " ^
  "Remove-Item Kinect10.obj, Kinect10.exp, Kinect10.lib -ErrorAction SilentlyContinue"
if errorlevel 1 exit /b 1
echo Build succeeded: %~dp0Kinect10.dll
