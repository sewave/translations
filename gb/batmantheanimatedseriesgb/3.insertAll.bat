@echo off
set T_FILENAME="TR_Batman - The Animated Series (USA, Europe).gb"
set S_FILENAME="Batman - The Animated Series (USA, Europe).gb"
set SCRIPTNAME="batmantheanimatedseriesgb"
del %T_FILENAME%
REM copy %S_FILENAME% %T_FILENAME%
python insert_all.py
java -jar Hextractor.jar -ih %SCRIPTNAME%.hex %T_FILENAME%
REM java -jar Hextractor.jar -h %SCRIPTNAME%.tbl tr_%SCRIPTNAME%.ext %T_FILENAME%
java -jar Hextractor.jar -fcg %T_FILENAME%
pause
