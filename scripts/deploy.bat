@echo off
rem Double-click to deploy the President Watch API (watch-be) to the production server. See deploy.ps1.
powershell -NoProfile -ExecutionPolicy Bypass -File "%~dp0deploy.ps1" %*
