@echo off
set T_FILENAME="TR_Asterix and the Secret Mission (Europe) (En,Fr,De).gg"
set SCRIPTNAME="asterixandthesecretmissiongg"
java -jar Hextractor.jar -eh %T_FILENAME% %SCRIPTNAME%.ext.hex
pause
