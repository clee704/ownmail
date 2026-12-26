---
id: TASK-206
title: Suggest a spelling when a search finds nothing
status: Done
assignee: []
created_date: '2026-12-25 23:57'
updated_date: '2026-12-26 07:45'
labels:
  - search
dependencies: []
priority: medium
ordinal: 179000
---

## Description

<!-- SECTION:DESCRIPTION:BEGIN -->
A misspelled word such as mortage or reciept returns nothing in ownmail, with no hint. Gmail shows "Did you mean: mortgage". Apple Mail finds the messages with the corrected word.

Suggest a word that the archive contains, and let the reader run that search with one click. Leave the results of the typed search unchanged. Found on 2026-12-25 by running the same searches in ownmail, Gmail and Apple Mail on one real archive.
<!-- SECTION:DESCRIPTION:END -->

## Acceptance Criteria
<!-- AC:BEGIN -->
- [x] #1 A search with one misspelled word and no results suggests a similar word that occurs in the archive
- [x] #2 The suggestion runs as a new search only when the reader chooses it
- [x] #3 A search with results, or with no similar word in the archive, shows no suggestion
- [x] #4 The suggestion adds no noticeable delay on a large archive, measured and recorded in the notes
<!-- AC:END -->

## Implementation Notes

<!-- SECTION:NOTES:BEGIN -->
Implemented in ownmail/spelling.py, for the web reader only. The stored index is unchanged.

How a suggestion is chosen:
- A word is misspelled if no visible message has it in the searched column. Each one-letter change of it (added, dropped, replaced or two swapped) is looked up in the index, and the most frequent matches are tried first, up to three.
- The corrected query must find a message. Up to three of the messages it finds are read, and the word shown must occur in one of them, because the index holds stems such as mortgag.
- Corrected: plain words, words in quoted phrases, and words in from:, to:, subject: and attachment:. Skipped: excluded words, other filters, prefixes, addresses, codes with digits, words under 4 or over 24 letters, and non-Latin words. Two misspelled words that must both match get no suggestion.

Why no fts5vocab table: reading the whole vocabulary also reads every list of matching messages, which took 4.7 s on the synthetic index below. One-letter changes need at most about 1,300 lookups per word at any index size.

Measured on synthetic mail: 120,000 messages of 200 words, 513,277 distinct index terms with skewed frequency, 259 MB database. Median wall time of 5 runs, on a Mac busy with other work (load average above 30). Cold means the database's file cache was dropped first.

| Search | Page without suggestion, cold / warm | Suggestion adds, cold / warm |
|---|---|---|
| mortage | 1,775 / 253 ms | 259 / 26 ms |
| reciept | 2,313 / 186 ms | 197 / 25 ms |
| mortage payment | 1,175 / 162 ms | 243 / 29 ms |
| subject:reciept | 1,184 / 198 ms | 211 / 22 ms |
| one unknown word of 24 letters | 1,058 / 309 ms | 164 / 150 ms |
| three unknown words | 814 / 132 ms | 207 / 152 ms |

Processor time for the suggestion was 14 to 54 ms. The first version fetched every match of the corrected search and took up to 1 s cold, so search_matches now accepts a limit.

Caveats:
- A word two changes away gets no suggestion, such as definatly for definitely.
- A misspelling that also occurs in a visible message counts as a known word.
- The timings used small message files. Reading large messages adds time; the smallest of the first 20 matches are read.
<!-- SECTION:NOTES:END -->
