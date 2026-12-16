@echo off
set T_FILENAME="TR_Doom Troopers (USA).md"
set SCRIPTNAME="doomtrooperssmd"
java -jar Hextractor.jar -eh %T_FILENAME% %SCRIPTNAME%.ext.hex
pause
