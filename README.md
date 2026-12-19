# DocuGate v0.8.1 (Base workflow plus Pro features, real print confirmation, Windows installer)

Controlled document issuance for pharma. Tested engine plus desktop screens (PySide6) for the **Base** workflow.

## What works
- Users, roles (Admin, QA, QC, Manufacturing), password policy, lockout after 5 failures
- Tamper-evident audit trail (read-only table plus hash chain, `db.verify_audit`)
- Product master (QA only), upload with mandatory fields, version proposed by the app, CC number mandatory
- Approve (uploader cannot approve own document), make effective, old version auto-obsolete after warning, future effective dates
- QC issue request / BPCR indent (batch number auto-generated), QA approval (requester cannot approve), set numbers 0001/26, print with set number and date/time on every page, 'Print successful' only when every print succeeds
- Return with batch mapping from the batch register, retrieval list, uncontrolled copy stamp, issue register
- Batch numbering scheme defined by QA (locked after first batch; schemes that could repeat a number are refused), voided numbers never reused
- Licence: per machine, 2 years, offline, 60-day banner, 30-day grace, then read-only; 30-day Trial

## Run
    pip install -r requirements.txt          # to run
    pip install -r requirements-dev.txt      # to run the tests
    python -m docugate.app                 # starts the application (first run creates the Admin user)
    python -m pytest -q                    # 74 tests, screens are tested headless
    python tools/make_license.py init                 # once, vendor side
    python tools/make_license.py issue --edition Base --machine <ID> --customer "Acme"

## Screens
Login, Dashboard, Documents (upload, approve, make effective with warning, uncontrolled copy), Issue (request, approve and print, reject), Re-print (reason optional in Base, mandatory in Pro, MaxPro and Trial; set number unchanged, copy marked REPRINT n), Returns (batch mapping), Registers (issue, batch, retrieval, audit with integrity check), Admin (products, batch scheme with live preview, users, licence activation). Idle auto-lock and Switch user for the shared PC. Trial: watermark, 25-set cap, banner.

E-signature (Pro and above): approvals, effective date, issue approval, re-print approval, receipt of returns and destruction ask for the user's password at the moment of signing. A wrong password counts towards the lockout and nothing is saved. Each signature stores name, date and time and meaning (Registers, Signatures). Base records the logged-in user and time only.

SOP training (Pro and above): QA issues numbered training copies (T-0001/26) after approval, then authorises usage with a mandatory training completion %. Below 100%: reason, pending personnel (employee ID, name, department, reason for excuse) and a second QA user's confirmation are mandatory. A Pro SOP cannot become effective before usage is authorised. Pending staff stay on a follow-up list until closed. Base has no training gate.

Offline registration (Pro and above): sets photocopied from the contingency master and stamped by hand during downtime are back-entered with their own number series (OFF-0001/26), the actual issue time, a mandatory downtime reference, and the entry time kept separately. Entries made later than the Admin-set hours are marked LATE. Gaps in the paper series show in red until each number is registered or accounted for as unused. The version must have been effective on the issue date. In MaxPro a second QA user verifies each entry. Offline sets join returns, retrieval and reconciliation.

Extra fields (Pro and above): customer QA adds fields to the upload and indent forms (text, number, date, choice; mandatory or not; retired, never deleted). Values are validated, stored with the record and shown in the Documents and Issue tables. MaxPro adds conditions (only for a document type or a product).

Numbering schemes (Pro and above): QA designs named batch schemes (prefix, site code in MaxPro, product code, year, month, separator, digits, reset) with a live preview and signs them. A BPCR picks its scheme at first upload and later versions keep it. A scheme revision is a new version: numbers already issued stay, the running number carries on. A scheme that could repeat a number is refused, and two schemes that would produce the same number are caught at the indent with a clear message. Base has one default scheme.

Contingency master: printed automatically when a version becomes effective (also when a scheduled version activates); QA can print it again from Documents.

## Printing
Pages are drawn straight to the printer, so no PDF viewer has to be installed. On Windows the print queue is watched
(pywin32): "Print successful" appears only when the job has left the queue without an error. Paper out, offline,
user intervention, blocked or deleted jobs, and jobs stuck past the timeout, are reported as failures with a message.
A job that is too fast to be seen is accepted after a short grace time. On a system without queue status the result is
reported as sent but not confirmed. Admin, Printer: choose the printer and print a test page.

## Licence check
The licence signature is verified by a built-in plain-Python Ed25519 check (`docugate/ed25519.py`), so the installed program has no native crypto library that could fail to load. Only the vendor tool `tools/make_license.py` uses the `cryptography` package (`requirements-vendor.txt`).

## Windows installer
`.github/workflows/build-windows.yml` builds `DocuGate-Setup-<version>.exe` on a Windows runner: tests, PyInstaller,
Inno Setup, then a self test of the packaged program and of a silent install. See `docs/INSTALL.md`.
Records live in `C:\ProgramData\DocuGate`, shared by every Windows user on the PC, and the uninstaller never deletes them.
The machine ID comes from the Windows MachineGuid, so it does not change with network adapters.
`DocuGate.exe --selftest <file>` checks the database, PDF stamping and print pipeline and writes the result to a file.

## Not built yet
- Trying the installer and the print confirmation on a real Windows PC with a real printer (built and self-tested on a Linux build and by the tests, not yet on Windows hardware)
- .docx to PDF conversion needs LibreOffice or Word on the PC
- Pro and MaxPro features still to build: review stage, dual signature on other steps, network and multi-site, analytics, QMS integration
- Scheduled backup
