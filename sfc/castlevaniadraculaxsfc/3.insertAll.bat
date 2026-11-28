@echo off
set T_FILENAME="TR_Castlevania - Dracula X (USA).sfc"
set S_FILENAME="Castlevania - Dracula X (USA).sfc"
set SCRIPTNAME="castlevaniadraculaxsfc"
del %T_FILENAME%
REM copy %S_FILENAME% %T_FILENAME%
python insert_all.py
java -jar Hextractor.jar -ih %SCRIPTNAME%.hex %T_FILENAME%
REM java -jar Hextractor.jar -h %SCRIPTNAME%.tbl tr_%SCRIPTNAME%.ext %T_FILENAME%
java -jar Hextractor.jar -fcs %T_FILENAME%
pause
