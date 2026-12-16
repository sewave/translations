@echo off
set T_FILENAME="Batman - The Animated Series (USA, Europe).gb"
set SCRIPTNAME="batmantheanimatedseriesgb"
REM java -jar Hextractor.jar -a %SCRIPTNAME%.tbl %T_FILENAME% %SCRIPTNAME%.ext %SCRIPTNAME%.off
python extract_all.py
pause
