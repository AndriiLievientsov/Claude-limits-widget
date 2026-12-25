@echo off
rem Run the widget without a console window
where pythonw >nul 2>nul && (start "" pythonw "%~dp0limits_widget.py") || (start "" pyw "%~dp0limits_widget.py")
