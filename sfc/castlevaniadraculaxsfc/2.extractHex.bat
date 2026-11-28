@echo off
set T_FILENAME="TR_Castlevania - Dracula X (USA).sfc"
set SCRIPTNAME="castlevaniadraculaxsfc"
java -jar Hextractor.jar -eh %T_FILENAME% %SCRIPTNAME%.ext.hex
pause
