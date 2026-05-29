@echo off
pushd "%~dp0"
echo ============================================
echo  Push code to GitHub
echo ============================================
echo.
echo Repository:
git remote get-url origin
echo.
echo Running: git push -u origin main
echo (If GitHub login is requested, please sign in.)
echo.
git push -u origin main
echo.
echo ============================================
echo  If you see "main -> main" above = SUCCESS.
echo  If you see an error, copy it and share it.
echo ============================================
popd
pause
