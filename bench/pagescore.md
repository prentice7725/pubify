# Grading a page (page score)

You are grading pages of an e-book that was made from a PDF by a converter. You know
nothing about the converter and you are not asked to fix anything.

For each item `iNNN` there are up to three pictures in the folder you were given:

- `iNNN_cmp.png`: on the left the source page with a box around each block the
  converter found, on the right the same content as it shows on a 390 px wide phone
  screen. Look at this one first.
- `iNNN_pdf.png` and `iNNN_epub.png`: the two sides alone, larger. Open them when the
  first picture is too small to decide.

Read only the pictures of your items. Do not read any other file in or near the folder.

Compare what a reader of the source page gets with what a reader of the phone screen
gets, and give the page one grade:

- **CLEAN**: the same content in the same order and structure. A long line that wraps
  on the narrow screen is not a defect.
- **MINOR**: everything is there and reads correctly, but something of the look or a
  small detail is off: bold, italics or a code face lost inside a sentence, a stray or
  missing space, a heading that looks weaker than in the source, a box or frame gone.
- **MAJOR**: a reader is misled or has to guess. Text is missing, doubled or out of
  order; a sentence, list item or caption is cut in two or two are run together; a
  heading is shown as plain text or plain text as a heading; a list has lost its
  levels; a picture is cut, in pieces, missing, or its parts came out as loose text;
  running text is shown only inside a picture; code has lost lines, indentation or
  characters; a table has lost rows, cells or its header; a page number or running
  header is in the text.

A block of the source page that continues from the page before or goes on to the next
may be missing from the phone screen of this page: that is not a defect.

Answer with JSON only, one object per item, in the order of the items:

```json
[{"item": "i001", "grade": "MAJOR", "defects": ["p60-b0005: the diagram is cut on the right"]}]
```

Name each defect by the block id printed over the block and say in one sentence what
is wrong. Give an empty list for a clean page. If you could not decide between two
grades, give the worse one and end the sentence with "(borderline)".
