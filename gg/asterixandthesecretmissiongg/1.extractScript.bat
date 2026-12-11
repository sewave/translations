@echo off
set T_FILENAME="Asterix and the Secret Mission (Europe) (En,Fr,De).gg"
set SCRIPTNAME="asterixandthesecretmissiongg"
REM java -jar Hextractor.jar -a %SCRIPTNAME%.tbl %T_FILENAME% %SCRIPTNAME%.ext %SCRIPTNAME%.off
python extract_all.py
pause
