@echo off
set T_FILENAME="Castlevania - Dracula X (USA).sfc"
set SCRIPTNAME="castlevaniadraculaxsfc"
python extract_all.py
REM java -jar Hextractor.jar -a %SCRIPTNAME%.tbl %T_FILENAME% %SCRIPTNAME%.ext %SCRIPTNAME%.off
pause
