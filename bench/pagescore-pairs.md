# Grading two versions of a page (paired page score)

You are grading pages of an e-book that was made from a PDF by a converter. For each
item there are two conversions of the same source page, called `x` and `y`. You do not
know which is the older one, and for each item the letters were given by a coin, so `x`
of one item says nothing about `x` of another. You know nothing about the converter and
you are not asked to fix anything.

For each item `iNNN` the folder holds, for each of `x` and `y`:

- `iNNN_x_cmp.png` / `iNNN_y_cmp.png`: on the left the source page with a box around
  each block the converter found, on the right the same content as it shows on a 390 px
  wide phone screen. Look at these two first.
- `iNNN_x_pdf.png`, `iNNN_x_epub.png` (and the same for `y`): the two sides alone,
  larger. Open them when the first picture is too small to decide.

Read only the pictures of your items. Do not read any other file in or near the folder.

The two versions differ somewhere on the page, often in one place only. Find what
differs between the two phone screens. Then:

1. Grade each version by itself, as a reader of the phone screen against a reader of
   the source page:
   - **CLEAN**: the same content in the same order and structure. A long line that
     wraps on the narrow screen is not a defect.
   - **MINOR**: everything is there and reads correctly, but something of the look or a
     small detail is off: bold, italics or a code face lost inside a sentence, a stray
     or missing space, a heading that looks weaker than in the source, a box gone.
   - **MAJOR**: a reader is misled or has to guess. Text is missing, doubled or out of
     order; a sentence, list item or caption is cut in two or two are run together; a
     heading is shown as plain text or plain text as a heading; a list has lost its
     levels; a picture is cut, in pieces, missing, or its parts came out as loose text;
     running text is shown only inside a picture; code has lost lines, indentation or
     characters; a table has lost rows, cells or its header; a page number or running
     header is in the text.
2. Say which version is closer to the source page: `"x"`, `"y"`, or `"same"` when the
   difference makes no version better for a reader (or you cannot find a difference).
   The two may have the same grade and one still be better.

A block of the source page that continues from the page before or goes on to the next
may be missing from the phone screen of this page: that is not a defect.

Answer with JSON only, one object per item, in the order of the items:

```json
[{"item": "i001", "x": "MAJOR", "y": "MINOR", "better": "y", "diff": "p60-b0005: x shows the sub-heading as plain text, y as a heading", "why": "the heading is a heading in the source"}]
```

`diff` says in one sentence what differs between the two, naming the block id printed
over the block. `why` says in one sentence why one is better, or why neither is.
