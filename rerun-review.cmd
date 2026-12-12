@echo off
cd /d "%~dp0"
python workflow.py review-file review-tests\c2a04def
if errorlevel 1 (
 echo Review did not complete.
) else (
 echo Report: review-tests\c2a04def\review.json
)
pause
