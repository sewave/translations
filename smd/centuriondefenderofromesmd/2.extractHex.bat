@echo off
set T_FILENAME="TR_Centurion - Defender of Rome (USA, Europe).md"
set SCRIPTNAME="centuriondefenderofromesmd"
java -jar Hextractor.jar -eh %T_FILENAME% %SCRIPTNAME%.ext.hex
pause
