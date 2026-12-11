@echo off
set T_FILENAME="Asterix and the Secret Mission (Europe, Brazil) (En,Fr,De).sms"
set SCRIPTNAME="asterixandthesecretmissionsms"
python extract_all.py
REM java -jar Hextractor.jar -a %SCRIPTNAME%.tbl %T_FILENAME% %SCRIPTNAME%.ext %SCRIPTNAME%.off
pause
