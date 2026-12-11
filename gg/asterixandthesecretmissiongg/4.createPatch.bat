@echo off
set T_FILENAME="TR_Asterix and the Secret Mission (Europe) (En,Fr,De).gg"
set S_FILENAME="Asterix and the Secret Mission (Europe) (En,Fr,De).gg"
set SCRIPTNAME="asterixandthesecretmissiongg"
java -jar Hextractor.jar -cip %S_FILENAME% %T_FILENAME% %SCRIPTNAME%.ips
java -jar Hextractor.jar -frm %SCRIPTNAME%_readme.txt  %SCRIPTNAME%_readme.txt %S_FILENAME%
pause
