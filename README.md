# DocuGate v0.4 (Base workflow, re-print, retrieval, destruction, reconciliation)

Controlled document issuance for pharma. Tested engine plus desktop screens (PySide6) for the **Base** workflow.

## What works (13 tests)
- Users, roles (Admin, QA, QC, Manufacturing), password policy, lockout after 5 failures
- Tamper-evident audit trail (read-only table plus hash chain, `db.verify_audit`)
- Product master (QA only), upload with mandatory fields, version proposed by the app, CC number mandatory
- Approve (uploader cannot approve own document), make effective, old version auto-obsolete after warning, future effective dates
- QC issue request / BPCR indent (batch number auto-generated), QA approval (requester cannot approve), set numbers 0001/26, print with set number and date/time on every page, 'Print successful' only when every print succeeds
- Return with batch mapping from the batch register, retrieval list, uncontrolled copy stamp, issue register
- Batch numbering scheme defined by QA (locked after first batch; schemes that could repeat a number are refused), voided numbers never reused
- Licence: per machine, 2 years, offline, 60-day banner, 30-day grace, then read-only; 30-day Trial

## Run
    pip install -r requirements.txt
    python -m docugate.app                 # starts the application (first run creates the Admin user)
    python -m pytest -q                    # 31 tests, screens are tested headless
    python tools/make_license.py init                 # once, vendor side
    python tools/make_license.py issue --edition Base --machine <ID> --customer "Acme"

## Screens
Login, Dashboard, Documents (upload, approve, make effective with warning, uncontrolled copy), Issue (request, approve and print, reject), Re-print (reason optional in Base, mandatory in Pro, MaxPro and Trial; set number unchanged, copy marked REPRINT n), Returns (batch mapping), Registers (issue, batch, retrieval, audit with integrity check), Admin (products, batch scheme with live preview, users, licence activation). Idle auto-lock and Switch user for the shared PC. Trial: watermark, 25-set cap, banner.

Contingency master: printed automatically when a version becomes effective (also when a scheduled version activates); QA can print it again from Documents.

## Not built yet
- Windows installer (PyInstaller), review of screens on a real PC with a real printer
- Printer job confirmation from the Windows spooler (today: hand-over to default printer)
- .docx to PDF conversion needs LibreOffice or Word on the PC
- Pro and MaxPro features still to build: e-signature, SOP training gate, numbering builder with several schemes, extra fields, offline registration, review stage, dual signature, network and multi-site
- Scheduled backup
