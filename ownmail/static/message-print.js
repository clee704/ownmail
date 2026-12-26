// The Print page opens the dialog once images have loaded, so they print.
// The page stays open afterwards, so a cancelled dialog can be retried.
window.addEventListener('load', function() { window.print(); });

// The message is inert on screen. A saved PDF would then lose its headings and
// other structure, so it is not inert while the browser prints.
(function() {
    const message = document.getElementById('ownmail-pdf-body');
    if (!message) return;
    window.addEventListener('beforeprint', function() { message.inert = false; });
    window.addEventListener('afterprint', function() { message.inert = true; });
})();
