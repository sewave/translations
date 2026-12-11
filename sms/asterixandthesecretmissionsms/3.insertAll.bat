@echo off
set T_FILENAME="TR_Asterix and the Secret Mission (Europe, Brazil) (En,Fr,De).sms"
set S_FILENAME="Asterix and the Secret Mission (Europe, Brazil) (En,Fr,De).sms"
set SCRIPTNAME="asterixandthesecretmissionsms"
del %T_FILENAME%
REM copy %S_FILENAME% %T_FILENAME%
python insert_all.py
java -jar Hextractor.jar -ih %SCRIPTNAME%.hex %T_FILENAME%
REM java -jar Hextractor.jar -h %SCRIPTNAME%.tbl tr_%SCRIPTNAME%.ext %T_FILENAME%
java -jar Hextractor.jar -fcsms %T_FILENAME%
pause
