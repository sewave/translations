@echo off
set T_FILENAME="TR_Asterix and the Secret Mission (Europe) (En,Fr,De).gg"
set S_FILENAME="Asterix and the Secret Mission (Europe) (En,Fr,De).gg"
set SCRIPTNAME="asterixandthesecretmissiongg"
del %T_FILENAME%
REM copy %S_FILENAME% %T_FILENAME%
python insert_all.py
java -jar Hextractor.jar -ih %SCRIPTNAME%.hex %T_FILENAME%
REM java -jar Hextractor.jar -h %SCRIPTNAME%.tbl tr_%SCRIPTNAME%.ext %T_FILENAME%
pause
