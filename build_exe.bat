@echo off
rem Sastavljanje samostalnog .exe za kolege (mapa dist\Pokrivnost).
cd /d "%~dp0"

echo Provjeravam pakete...
python -m pip install --quiet pyinstaller pymupdf numpy pillow scipy openpyxl

echo Gradim .exe...
python -m PyInstaller --noconfirm --clean pokrivnost.spec
if errorlevel 1 goto greska

echo Kopiram upute...
if exist "CITAJ ME.txt" copy /y "CITAJ ME.txt" "dist\Pokrivnost\CITAJ ME.txt" >nul

echo Zipam za slanje...
powershell -NoProfile -Command "Add-Type -A System.IO.Compression.FileSystem; $z='%~dp0Pokrivnost-program.zip'; if(Test-Path $z){Remove-Item $z -Force}; [IO.Compression.ZipFile]::CreateFromDirectory('%~dp0dist\Pokrivnost',$z,'Optimal',$true)"

echo.
echo GOTOVO.
echo   Mapa:  dist\Pokrivnost\
echo   ZIP:   Pokrivnost-program.zip
goto kraj

:greska
echo.
echo GRESKA pri gradnji. Provjeri poruke gore.

:kraj
pause
