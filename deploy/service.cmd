@echo off
chcp 65001 >nul
setlocal EnableExtensions

set "DEPLOY_DIR=%~dp0"
for %%I in ("%DEPLOY_DIR%..") do set "BASE_DIR=%%~fI"

set "CONFIG_FILE=%DEPLOY_DIR%aqmi-service.env"
set "WRAPPER_EXE=%DEPLOY_DIR%aqmi-service.exe"
set "WRAPPER_XML=%DEPLOY_DIR%aqmi-service.xml"

set "SERVICE_ID=AQMI_SERVICE"
set "SERVICE_NAME=AQMI_SERVICE"
set "SERVICE_DESC=AQMI FastAPI service powered by WinSW."

set "ACTION="
set "PYTHON_EXE=%BASE_DIR%\.venv\Scripts\python.exe"
set "APP_MODULE=aqmi.server.app"
set "UVICORN_WORKERS=1"
set "DEBUG=False"
set "PYTHONUNBUFFERED=1"
set "PYTHONIOENCODING=utf-8"
set "LOG_DIR=%DEPLOY_DIR%logs"
set "INTERACTIVE="
set "EXIT_AFTER_PARSE="

call :ensure_config
if errorlevel 1 exit /b %errorlevel%
call :load_config
if errorlevel 1 exit /b %errorlevel%
set "LEGACY_LOG_DIR=%BASE_DIR%\logs\winsw"
if not defined LOG_DIR set "LOG_DIR=%DEPLOY_DIR%logs"
if /i "%LOG_DIR%"=="%LEGACY_LOG_DIR%" set "LOG_DIR=%DEPLOY_DIR%logs"
call :parse_args %*
if errorlevel 1 exit /b %errorlevel%
if defined EXIT_AFTER_PARSE exit /b 0
if defined ACTION goto :run
set "INTERACTIVE=1"
goto :action_menu

:parse_args
if "%~1"=="" exit /b 0
call :parse_action "%~1"
if defined ACTION shift
:parse_loop
if "%~1"=="" exit /b 0
if /i "%~1"=="--python-exe" (
  if "%~2"=="" (
    echo Missing value for --python-exe
    exit /b 1
  )
  set "PYTHON_EXE=%~2"
  shift
  shift
  goto :parse_loop
)
if /i "%~1"=="--app-module" (
  if "%~2"=="" (
    echo Missing value for --app-module
    exit /b 1
  )
  set "APP_MODULE=%~2"
  shift
  shift
  goto :parse_loop
)
if /i "%~1"=="--workers" (
  if "%~2"=="" (
    echo Missing value for --workers
    exit /b 1
  )
  set "UVICORN_WORKERS=%~2"
  shift
  shift
  goto :parse_loop
)
if /i "%~1"=="--debug" (
  if "%~2"=="" (
    echo Missing value for --debug
    exit /b 1
  )
  set "DEBUG=%~2"
  shift
  shift
  goto :parse_loop
)
if /i "%~1"=="--python-unbuffered" (
  if "%~2"=="" (
    echo Missing value for --python-unbuffered
    exit /b 1
  )
  set "PYTHONUNBUFFERED=%~2"
  shift
  shift
  goto :parse_loop
)
if /i "%~1"=="--python-ioencoding" (
  if "%~2"=="" (
    echo Missing value for --python-ioencoding
    exit /b 1
  )
  set "PYTHONIOENCODING=%~2"
  shift
  shift
  goto :parse_loop
)
if /i "%~1"=="--log-dir" (
  if "%~2"=="" (
    echo Missing value for --log-dir
    exit /b 1
  )
  set "LOG_DIR=%~2"
  shift
  shift
  goto :parse_loop
)
if /i "%~1"=="--base-dir" (
  if "%~2"=="" (
    echo Missing value for --base-dir
    exit /b 1
  )
  set "BASE_DIR=%~2"
  set "PYTHON_EXE=%~2\.venv\Scripts\python.exe"
  shift
  shift
  goto :parse_loop
)
if /i "%~1"=="--service-id" (
  if "%~2"=="" (
    echo Missing value for --service-id
    exit /b 1
  )
  set "SERVICE_ID=%~2"
  shift
  shift
  goto :parse_loop
)
if /i "%~1"=="--service-name" (
  if "%~2"=="" (
    echo Missing value for --service-name
    exit /b 1
  )
  set "SERVICE_NAME=%~2"
  shift
  shift
  goto :parse_loop
)
if /i "%~1"=="--service-desc" (
  if "%~2"=="" (
    echo Missing value for --service-desc
    exit /b 1
  )
  set "SERVICE_DESC=%~2"
  shift
  shift
  goto :parse_loop
)
if /i "%~1"=="--help" (
  call :usage
  set "EXIT_AFTER_PARSE=1"
  exit /b 0
)
echo Unknown argument: %~1
call :usage
exit /b 1

:parse_action
if /i "%~1"=="install" set "ACTION=install"
if /i "%~1"=="uninstall" set "ACTION=uninstall"
if /i "%~1"=="start" set "ACTION=start"
if /i "%~1"=="stop" set "ACTION=stop"
if /i "%~1"=="restart" set "ACTION=restart"
if /i "%~1"=="status" set "ACTION=status"
if /i "%~1"=="refresh" set "ACTION=refresh"
if /i "%~1"=="write-config" set "ACTION=write-config"
exit /b 0

:usage
echo Usage:
echo   service.cmd install [options]
echo   service.cmd status^|start^|stop^|restart^|refresh^|uninstall^|write-config
echo.
echo Options:
echo   --python-exe path
echo   --app-module module
echo   --workers n
echo   --debug True^|False
echo   --python-unbuffered 1^|0
echo   --python-ioencoding value
echo   --log-dir path
echo   --base-dir path
echo   --service-id value
echo   --service-name value
echo   --service-desc value
echo.
echo Defaults:
echo   Module               : aqmi.server.app
echo   Workers              : 1
echo   Debug                : False
echo   Log dir              : .\logs
echo.
echo Config file:
echo   %CONFIG_FILE%
exit /b 0

:ensure_config
if exist "%CONFIG_FILE%" exit /b 0
(
  echo # AQMI WinSW service settings.
  echo # Update this file, then run: service.cmd refresh
  echo SERVICE_ID=%SERVICE_ID%
  echo SERVICE_NAME=%SERVICE_NAME%
  echo SERVICE_DESC=%SERVICE_DESC%
  echo PYTHON_EXE=%PYTHON_EXE%
  echo APP_MODULE=%APP_MODULE%
  echo UVICORN_WORKERS=%UVICORN_WORKERS%
  echo DEBUG=%DEBUG%
  echo PYTHONUNBUFFERED=%PYTHONUNBUFFERED%
  echo PYTHONIOENCODING=%PYTHONIOENCODING%
  echo LOG_DIR=%LOG_DIR%
) > "%CONFIG_FILE%"
if errorlevel 1 (
  echo Failed to write config file: %CONFIG_FILE%
  exit /b 1
)
exit /b 0

:load_config
for /f "usebackq eol=# tokens=1,* delims==" %%A in ("%CONFIG_FILE%") do (
  if /i "%%~A"=="SERVICE_ID" set "SERVICE_ID=%%~B"
  if /i "%%~A"=="SERVICE_NAME" set "SERVICE_NAME=%%~B"
  if /i "%%~A"=="SERVICE_DESC" set "SERVICE_DESC=%%~B"
  if /i "%%~A"=="PYTHON_EXE" set "PYTHON_EXE=%%~B"
  if /i "%%~A"=="APP_MODULE" set "APP_MODULE=%%~B"
  if /i "%%~A"=="UVICORN_WORKERS" set "UVICORN_WORKERS=%%~B"
  if /i "%%~A"=="DEBUG" set "DEBUG=%%~B"
  if /i "%%~A"=="PYTHONUNBUFFERED" set "PYTHONUNBUFFERED=%%~B"
  if /i "%%~A"=="PYTHONIOENCODING" set "PYTHONIOENCODING=%%~B"
  if /i "%%~A"=="LOG_DIR" set "LOG_DIR=%%~B"
)
exit /b 0

:save_config
(
  echo # AQMI WinSW service settings.
  echo # Update this file, then run: service.cmd refresh
  echo SERVICE_ID=%SERVICE_ID%
  echo SERVICE_NAME=%SERVICE_NAME%
  echo SERVICE_DESC=%SERVICE_DESC%
  echo PYTHON_EXE=%PYTHON_EXE%
  echo APP_MODULE=%APP_MODULE%
  echo UVICORN_WORKERS=%UVICORN_WORKERS%
  echo DEBUG=%DEBUG%
  echo PYTHONUNBUFFERED=%PYTHONUNBUFFERED%
  echo PYTHONIOENCODING=%PYTHONIOENCODING%
  echo LOG_DIR=%LOG_DIR%
) > "%CONFIG_FILE%"
if errorlevel 1 (
  echo Failed to save config file: %CONFIG_FILE%
  exit /b 1
)
exit /b 0

:require_admin
whoami /groups | findstr /c:"S-1-16-12288" /c:"S-1-16-16384" /c:"S-1-16-20480" >nul 2>nul
if not errorlevel 1 exit /b 0
whoami /groups | findstr /i /c:"High Mandatory Level" /c:"System Mandatory Level" >nul 2>nul
if not errorlevel 1 exit /b 0
net session >nul 2>nul
if not errorlevel 1 exit /b 0
echo This command must be run from an elevated Administrator console.
exit /b 1

:verify_runtime
if exist "%PYTHON_EXE%" exit /b 0
echo Missing Python executable: %PYTHON_EXE%
exit /b 1

:write_xml_file
set "SERVICE_EXECUTABLE=%PYTHON_EXE%"
set "SERVICE_ARGUMENTS=-m %APP_MODULE%"
(
  echo ^<service^>
  echo   ^<id^>%SERVICE_ID%^</id^>
  echo   ^<name^>%SERVICE_NAME%^</name^>
  echo   ^<description^>%SERVICE_DESC%^</description^>
  echo.
  echo   ^<executable^>%SERVICE_EXECUTABLE%^</executable^>
  echo   ^<arguments^>%SERVICE_ARGUMENTS%^</arguments^>
  echo   ^<workingdirectory^>%BASE_DIR%^</workingdirectory^>
  echo.
  echo   ^<env name="UVICORN_WORKERS" value="%UVICORN_WORKERS%" /^>
  echo   ^<env name="DEBUG" value="%DEBUG%" /^>
  echo   ^<env name="PYTHONUNBUFFERED" value="%PYTHONUNBUFFERED%" /^>
  echo   ^<env name="PYTHONIOENCODING" value="%PYTHONIOENCODING%" /^>
  echo.
  echo   ^<stoptimeout^>30 sec^</stoptimeout^>
  echo   ^<startmode^>Automatic^</startmode^>
  echo   ^<onfailure action="restart" delay="10 sec" /^>
  echo   ^<onfailure action="restart" delay="30 sec" /^>
  echo   ^<onfailure action="none" /^>
  echo.
  echo   ^<logpath^>%LOG_DIR%^</logpath^>
  echo   ^<log mode="roll-by-size"^>
  echo     ^<sizeThreshold^>10485760^</sizeThreshold^>
  echo     ^<keepFiles^>8^</keepFiles^>
  echo   ^</log^>
  echo ^</service^>
) > "%WRAPPER_XML%"
if errorlevel 1 (
  echo Failed to write WinSW config: %WRAPPER_XML%
  exit /b 1
)
exit /b 0

:run_wrapper
"%WRAPPER_EXE%" %~1
exit /b %errorlevel%

:print_context
echo.
echo Action              : %ACTION%
echo Service ID          : %SERVICE_ID%
echo Service name        : %SERVICE_NAME%
echo Settings            : %CONFIG_FILE%
echo Wrapper runtime     : %WRAPPER_EXE%
echo WinSW config        : %WRAPPER_XML%
echo Base dir            : %BASE_DIR%
echo Python executable   : %PYTHON_EXE%
echo App module          : %APP_MODULE%
echo Workers             : %UVICORN_WORKERS%
echo Debug               : %DEBUG%
echo Python unbuffered   : %PYTHONUNBUFFERED%
echo Python ioencoding   : %PYTHONIOENCODING%
echo Log dir             : %LOG_DIR%
echo.
exit /b 0

:finish
set "RESULT=%~1"
if not defined RESULT set "RESULT=0"
if defined INTERACTIVE (
  echo.
  if "%RESULT%"=="0" (
    echo Done.
  ) else (
    echo Failed. Exit code: %RESULT%.
  )
  echo Press any key to continue...
  pause >nul
  goto :action_menu
)
exit /b %RESULT%

:action_menu
set "ACTION="
echo.
echo AQMI Service Manager
echo.
echo   1. Install
echo   2. Uninstall
echo   3. Start
echo   4. Stop
echo   5. Restart
echo   6. Status
echo   7. Refresh
echo   8. Write config only
echo   Q. Quit
echo.
choice /c 12345678Q /n /m "Select action: "
set "SELECT=%ERRORLEVEL%"
if "%SELECT%"=="9" exit /b 0
if "%SELECT%"=="8" set "ACTION=write-config" & goto :run
if "%SELECT%"=="7" set "ACTION=refresh" & goto :run
if "%SELECT%"=="6" set "ACTION=status" & goto :run
if "%SELECT%"=="5" set "ACTION=restart" & goto :run
if "%SELECT%"=="4" set "ACTION=stop" & goto :run
if "%SELECT%"=="3" set "ACTION=start" & goto :run
if "%SELECT%"=="2" set "ACTION=uninstall" & goto :run
if "%SELECT%"=="1" set "ACTION=install" & goto :run
goto :action_menu

:run
if not defined ACTION (
  echo Missing action.
  call :usage
  exit /b 1
)

if not exist "%WRAPPER_EXE%" (
  echo Missing WinSW executable: %WRAPPER_EXE%
  call :finish 1
  exit /b 1
)
if not exist "%LOG_DIR%" mkdir "%LOG_DIR%" >nul 2>nul
if errorlevel 1 (
  echo Failed to create log dir: %LOG_DIR%
  call :finish 1
  exit /b 1
)
call :verify_runtime
if errorlevel 1 (
  call :finish 1
  exit /b 1
)
call :save_config
if errorlevel 1 (
  call :finish 1
  exit /b 1
)
call :write_xml_file
if errorlevel 1 (
  call :finish 1
  exit /b 1
)

call :print_context

if /i "%ACTION%"=="write-config" (
  call :finish 0
  exit /b 0
)

if /i not "%ACTION%"=="status" (
  call :require_admin
  if errorlevel 1 (
    call :finish 1
    exit /b 1
  )
)

if /i "%ACTION%"=="install" (
  call :run_wrapper stop >nul 2>nul
  call :run_wrapper uninstall >nul 2>nul
  call :run_wrapper install
  if errorlevel 1 (
    call :finish 1
    exit /b 1
  )
  call :run_wrapper start
  if errorlevel 1 (
    call :finish 1
    exit /b 1
  )
  call :finish 0
  exit /b 0
)
if /i "%ACTION%"=="uninstall" (
  call :run_wrapper stop >nul 2>nul
  call :run_wrapper uninstall
  if errorlevel 1 (
    call :finish 1
    exit /b 1
  )
  call :finish 0
  exit /b 0
)
if /i "%ACTION%"=="start" (
  call :run_wrapper start
  if errorlevel 1 (
    call :finish 1
    exit /b 1
  )
  call :finish 0
  exit /b 0
)
if /i "%ACTION%"=="stop" (
  call :run_wrapper stop
  if errorlevel 1 (
    call :finish 1
    exit /b 1
  )
  call :finish 0
  exit /b 0
)
if /i "%ACTION%"=="restart" (
  call :run_wrapper restart
  if errorlevel 1 (
    call :finish 1
    exit /b 1
  )
  call :finish 0
  exit /b 0
)
if /i "%ACTION%"=="refresh" (
  call :run_wrapper refresh
  if errorlevel 1 (
    call :finish 1
    exit /b 1
  )
  call :finish 0
  exit /b 0
)
if /i "%ACTION%"=="status" (
  call :run_wrapper status
  if errorlevel 1 (
    call :finish 1
    exit /b 1
  )
  call :finish 0
  exit /b 0
)

echo Unsupported action: %ACTION%
call :finish 1
exit /b 1
