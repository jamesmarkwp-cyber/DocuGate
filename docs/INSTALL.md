# Installing DocuGate on Windows

1. In GitHub open **Actions, Build Windows installer, Run workflow** (or push a tag such as `v0.8`).
   When it finishes, download the artifact `DocuGate-Setup-<version>`. Tagged builds also attach the installer to the Release.
2. Run `DocuGate-Setup-<version>.exe` as administrator on the PC that will hold the records.
3. Start DocuGate. The first start asks for the Admin user ID and password. Until a licence key is entered the Trial runs (30 days, watermark, 25 sets).
4. Admin, **Printer**: choose the printer and press **Print test page**.
5. Admin, **Licence**: send the Machine ID shown there to the vendor and paste the key you receive.

Where things are kept
- Program: `C:\Program Files\DocuGate`
- Records, masters and the database: `C:\ProgramData\DocuGate` (shared by every Windows user on the PC). Back this folder up. The uninstaller never deletes it.

Updating: run the new installer over the old one. The database is upgraded automatically on first start.


## Requirements
- Windows 10 (version 1809 or later) or Windows 11, 64-bit. Windows 7, 8 and 8.1 are not supported (the screens use Qt 6).
- The Microsoft Visual C++ Redistributable 2015-2022 (x64). Most PCs have it; if the program will not start, install
  `vc_redist.x64.exe` from https://aka.ms/vs/17/release/vc_redist.x64.exe and try again.

## If DocuGate will not start
1. A message "DocuGate could not start" shows where the details were saved: `C:\ProgramData\DocuGate\crash.log`. Send that file to support.
2. To check an installation, run in a command window:
   `"C:\Program Files\DocuGate\DocuGate.exe" --selftest %TEMP%\docugate-check.txt`
   then open `docugate-check.txt`. It must end with `SELFTEST OK` and lists the database, print pipeline,
   licence signature check and the machine ID.
3. Version 0.8.0 could fail with "DLL load failed while importing _rust" on some PCs. Version 0.8.1 no longer uses that
   library, so install 0.8.1 or later.
