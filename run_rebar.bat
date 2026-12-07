@echo off
setlocal
python "C:\dev\orcaSlicer\orca_rebar_tubes.py" "%~1" --preset "C:\dev\orcaSlicer\high_torque.json" --in-place > "C:\dev\orcaSlicer\rebar_last_run.log" 2>&1
if errorlevel 1 (
    type "C:\dev\orcaSlicer\rebar_last_run.log"
    exit /b 1
)