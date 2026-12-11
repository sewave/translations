@echo off
set T_FILENAME="TR_Asterix and the Secret Mission (Europe, Brazil) (En,Fr,De).sms"
set SCRIPTNAME="asterixandthesecretmissionsms"
java -jar Hextractor.jar -eh %T_FILENAME% %SCRIPTNAME%.ext.hex
pause
