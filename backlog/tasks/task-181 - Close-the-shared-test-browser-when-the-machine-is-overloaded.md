---
id: TASK-181
title: Close the shared test browser when the machine is overloaded
status: Done
assignee: []
created_date: '2026-12-22 14:20'
updated_date: '2026-12-22 14:25'
labels:
  - chore
dependencies: []
priority: low
ordinal: 154000
---

## Description

<!-- SECTION:DESCRIPTION:BEGIN -->
The browser_server fixture in tests/conftest.py kills its Node server with SIGKILL when the server takes more than 10 seconds to close or does not start within 30 seconds. Playwright runs the browser in its own process group and gets no chance to stop it, so an idle browser can stay behind with parent process 1. This was seen after a suite run under heavy load.
<!-- SECTION:DESCRIPTION:END -->

## Acceptance Criteria
<!-- AC:BEGIN -->
- [x] #1 A browser that closes too slowly does not survive the fixture
- [x] #2 A browser that does not start in time does not survive the fixture
- [x] #3 When the Node server does not respond to SIGTERM, its browser's process group still ends
<!-- AC:END -->

## Implementation Plan

<!-- SECTION:PLAN:BEGIN -->
1. Move start and stop into functions a test can call with short deadlines.
2. Stop with stdin, then SIGTERM twice, then SIGKILL for the browser's group and the server.
3. Test a slow close, a slow start and a stopped server with processes the test starts.
4. Check the other tests and pdf_export.py for the same pattern.
<!-- SECTION:PLAN:END -->

## Implementation Notes

<!-- SECTION:NOTES:BEGIN -->
stop_browser_server in tests/conftest.py now handles session end and a failed start. It closes stdin, sends SIGTERM after 10 seconds and again after 5, and lets Playwright kill the browser's process group. If the Node server still runs 5 seconds later, the fixture kills the process groups led by the server's own children and then the server.

A healthy Chromium exits by itself when its server is killed, so only a browser that hangs or closes slowly stayed behind.

tests/test_browser_server.py uses a browser wrapper that outlasts every deadline and checks its process group after a slow close, a slow start and a stopped server. All three cases fail when the stop goes straight to SIGKILL for the server alone.

Other tests connect to this shared server, and the PDF tests start their renderer through pdf_export.py. pdf_export.py already sends SIGTERM twice with bounded waits, and the renderer's exit kills its browser (TASK-145), so it is unchanged. One case remains there: a renderer that ignores both signals while its browser also hangs.
<!-- SECTION:NOTES:END -->
