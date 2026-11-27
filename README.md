# Document-Converter
# DocConv — Offline Document Converter

DocConv is a Windows desktop app that converts documents **entirely on your own computer**. No file is uploaded and no internet connection is needed. It was built for private material such as medical records, where online converters are not acceptable.

It reads typed and scanned PDFs, Word files, text, Markdown and phone photos of paper documents. It writes Word, web page, Markdown, plain text, JSON and XML. It reports honestly on quality: when it cannot be sure of something, it tells you what to check instead of guessing.

## Features

- **Offline.** Every step runs locally. The OCR engine (Tesseract) ships inside the app.
- **Typed PDF → Word with its layout.** Pages are copied with pdf2docx. DocConv then checks the result against its own reading: lost characters, missing table rows and missing pictures are caught and reported.
- **Scanned PDFs and photos.** Text is read with Tesseract using confidence rules. Words it cannot read with confidence are kept as pictures, never guessed. Numbers read with low confidence are listed for you to check.
- **Forms in photos.** Labels such as "Name:" are joined to their values on the same tilted row, and only when a colon links them.
- **Real Word tables.** Tables are rebuilt as editable Word tables, with merged cells. Superscripts, subscripts and two-column layouts are kept.
- **Structured outputs for search systems.** JSON and XML outputs record where each block came from, the source file's fingerprint and the conversion warnings. The JSON package is a ZIP that also holds the pictures.
- **Self-installing and self-updating.** On first run the app installs itself, with a desktop icon; no administrator rights are needed. It updates from a shared folder such as Google Drive, and a failed update never breaks the working version.
- **Self-check.** `DocConv.exe --selftest` confirms that typed text, OCR, Word and JSON work on that computer.

## Supported conversions

| Input | Word | Web page | Markdown | Plain text | JSON (.zip) | XML |
|---|:-:|:-:|:-:|:-:|:-:|:-:|
| PDF (typed, scanned or mixed) | ✓ | ✓ | ✓ | ✓ | ✓ | ✓ |
| Word (.docx) | — | ✓ | ✓ | ✓ | ✓ | ✓ |
| Plain text (.txt) | ✓ | ✓ | ✓ | — | ✓ | ✓ |
| Markdown (.md) | ✓ | ✓ | — | ✓ | ✓ | ✓ |
| Photo (.jpg, .png) | ✓ | ✓ | ✓ | ✓ | ✓ | ✓ |

## How it works

```
input file → reader → common document model → exporter → output file
```

Each input format has a reader that turns the file into one shared document model: headings, paragraphs, tables, pictures and warnings. Each output format has an exporter that writes from that model. A new format therefore needs only one new reader or exporter.

Typed PDFs converted to Word are the exception: they go through pdf2docx to keep the page layout, followed by DocConv's own checks.

## Requirements

- Windows 10 or 11, 64-bit
- To run the packaged app: nothing else
- To develop:
  - Python 3.13
  - [Tesseract OCR](https://github.com/UB-Mannheim/tesseract/wiki), installed in `C:\Program Files\Tesseract-OCR`, or set `TESSERACT_DIR` to its folder

## Getting started (development)

```powershell
git clone <this repository>
cd docconv
py -3.13 -m venv .venv
.\.venv\Scripts\Activate.ps1
pip install -r requirements.txt

python check_environment.py   # checks Python, every library and Tesseract
python run_app.py             # opens DocConv
```

`requirements-lock.txt` lists the exact versions that were tested.

## Testing

```powershell
python run_tests.py
```

The test suite converts every sample in `samples\` into every output format: 37 conversions and 69 rule and fact checks, in under a minute. It compares the results with the saved results in `tests\` and reports any change.

To check a JSON, XML or Markdown package on its own:

```powershell
python verify_package.py <output file>
```

## Building a release

```powershell
python make_release.py
```

It stops at the first problem. The steps are:

1. Read the version from `docconv\__init__.py`.
2. Run the test suite.
3. Build `dist\DocConv\` with PyInstaller (`DocConv.spec`), with Tesseract included.
4. Run the built `DocConv.exe --selftest`.
5. Pack `releases\DocConv-<version>.zip` and check the ZIP.

Raise `APP_VERSION` in `docconv\__init__.py` before each release.

## Installing and updating

**First install.** Unzip `DocConv-<version>.zip` and run `DocConv\DocConv.exe`. It copies itself to `%LOCALAPPDATA%\DocConv\versions\<version>\` and makes desktop and Start-menu icons.

**Updates.** Put the new release ZIP in a Google Drive folder named `DocConv updates`, or in Downloads. DocConv finds it and offers an **Update** button. The update installs as follows:
- The new version unpacks into its own folder.
- It counts as installed only after its last file, `install-complete.txt`, is written.
- The icons then switch to it.

The previous version is kept.

**Error log.** Errors are written to `%LOCALAPPDATA%\DocConv\error_log.txt`. It holds program messages only, never document text.

## Project layout

```
docconv/
├── run_app.py              start DocConv during development
├── start_docconv.py        entry point of DocConv.exe (also --selftest)
├── run_tests.py            automatic test suite
├── verify_package.py       checks a JSON, XML or Markdown output
├── check_environment.py    checks the development setup
├── make_release.py         tests, builds, self-checks and zips a release
├── DocConv.spec            PyInstaller build description
├── requirements.txt
├── docconv/                the application
│   ├── app.py, details_dialog.py               window and optional details form
│   ├── files.py, convert.py, formats.py        input checks and conversion control
│   ├── reader_pdf.py, ocr.py, photo.py         PDF reading, OCR and photos
│   ├── reader_docx.py, reader_markdown.py, reader_txt.py, reader_image.py
│   ├── model.py, postprocess.py, assets.py     document model and shared checks
│   ├── pdf_to_docx.py, export_docx.py          Word output
│   ├── export_html.py, export_markdown.py, export_text.py, export_xml.py
│   ├── export_json.py, package.py              JSON package
│   └── selftest.py, errorlog.py, updater.py    self-check, error log, installer
├── samples/                test documents
└── tests/                  saved test results
```

## Known limitations

- Handwriting is not read. It is kept as a picture.
- OCR is tuned for English.
- The app runs on Windows only.

## Built with

[PyMuPDF](https://pymupdf.readthedocs.io/) · [pdf2docx](https://github.com/ArtifexSoftware/pdf2docx) · [python-docx](https://python-docx.readthedocs.io/) · [Tesseract OCR](https://github.com/tesseract-ocr/tesseract) · [CustomTkinter](https://github.com/TomSchimansky/CustomTkinter) · [tkinterdnd2](https://github.com/Eliav2/tkinterdnd2) · [markdown-it-py](https://github.com/executablebooks/markdown-it-py) · [Pillow](https://python-pillow.org/) · [PyInstaller](https://pyinstaller.org/)

## License

No license has been chosen yet. PyMuPDF is released under the AGPL-3.0, which affects how DocConv may be shared. Choose a license with that in mind.
