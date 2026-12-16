@echo off
set T_FILENAME="TR_Batman - The Animated Series (USA, Europe).gb"
set SCRIPTNAME="batmantheanimatedseriesgb"
java -jar Hextractor.jar -eh %T_FILENAME% %SCRIPTNAME%.ext.hex
pause
