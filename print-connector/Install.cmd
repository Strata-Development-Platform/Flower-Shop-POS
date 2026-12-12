@echo off
setlocal
set "target=%LOCALAPPDATA%\StrataFlowerShopPOS\PrintConnector\app"
if not exist "%~dp0app\FlowerShopPrintConnector.exe" (
    echo Extract the entire ZIP before running Install.cmd.
    pause
    exit /b 1
)
if not exist "%~dp0app\CloverUsb\FlowerShopCloverUsb.exe" (
    echo Clover USB support is missing. Download and extract the complete connector ZIP.
    pause
    exit /b 1
)
tasklist /FI "IMAGENAME eq FlowerShopPrintConnector.exe" /NH | find /I "FlowerShopPrintConnector.exe" >nul
if not errorlevel 1 (
    echo Right-click the Flower Shop POS Print Connector icon near the clock and choose Exit.
    echo Then run Install.cmd again.
    pause
    exit /b 1
)
robocopy "%~dp0app" "%target%" /E /R:2 /W:1 /NFL /NDL /NJH /NJS
if errorlevel 8 (
    echo Windows could not install all files. Check that the connector has exited and try again.
    pause
    exit /b 1
)
start "" "%target%\FlowerShopPrintConnector.exe"
