// Keep the page hidden until email-fit.js has laid out the message, so that
// the reader does not appear without it first. A browser shows the previous
// page meanwhile. A slow message must not hold the page back for long.
document.documentElement.classList.add('ownmail-message-pending');
setTimeout(function() { document.documentElement.classList.remove('ownmail-message-pending'); }, 400);
