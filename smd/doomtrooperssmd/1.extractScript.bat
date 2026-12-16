@echo off
set T_FILENAME="Doom Troopers (USA).md"
set SCRIPTNAME="doomtrooperssmd"
python extract_all.py
REM java -jar Hextractor.jar -a %SCRIPTNAME%.tbl %T_FILENAME% %SCRIPTNAME%.ext %SCRIPTNAME%.off
pause
