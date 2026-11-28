@echo off
set T_FILENAME="Centurion - Defender of Rome (USA, Europe).md"
set SCRIPTNAME="centuriondefenderofromesmd"
python extract_all.py
REM java -jar Hextractor.jar -a %SCRIPTNAME%.tbl %T_FILENAME% %SCRIPTNAME%.ext %SCRIPTNAME%.off
pause
