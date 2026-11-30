@echo off
chcp 65001 >nul
rem =====================================================================
rem deploy.cmd -- one-command setup: check Python, download & install deps,
rem                download & install OpenVINO (optional), verify OCR engine.
rem For daily start after setup, use start_server.cmd instead.
rem =====================================================================
cd /d "%~dp0"

echo ============================================================
echo  投标文件复核系统 - 一键部署
echo ============================================================
echo.

echo [1/5] Checking Python 3.9 ...
python --version 2>nul
if errorlevel 1 (
  echo   [ERROR] python not found in PATH.
  echo           Install Python 3.9 first and make sure "python" is on PATH.
  pause
  exit /b 1
)
echo   OK.

echo.
echo [2/5] Downloading dependencies (OCR model included) ...
python download_ocr.py vendor
if errorlevel 1 (
  echo   [ERROR] download_ocr.py failed. Check network to tsinghua mirror.
  pause
  exit /b 1
)
python -m pip install --no-deps --target vendor vendor\*.whl
echo   OK.

echo.
echo [3/5] OpenVINO engine (optional, 5-20x faster OCR) ...
choice /c yn /m "  Install OpenVINO? [y=yes, n=no]"
if errorlevel 2 goto :skip_ov
python download_ov.py vendor_ov
python -m pip install --no-deps --target vendor_ov vendor_ov\*.whl
echo   OpenVINO installed.
goto :after_ov
:skip_ov
echo   Skipped. Will fall back to onnxruntime (slower but works).
:after_ov

echo.
echo [4/5] Verifying OCR engine ...
python -c "import sys; sys.path.insert(0,'vendor'); import ocr_text; print('   engine:', ocr_text._ENGINE_NAME)"

echo.
echo [5/5] Done.
echo.
echo   下一步：运行 start_server.cmd 启动服务，
echo   浏览器打开 http://127.0.0.1:8767/
echo.
pause
