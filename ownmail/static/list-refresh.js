// Keep an open message list current. Opening the list, or returning to it, asks
// the server to check for mail. When a download finishes, the rows are updated
// in place around what the reader is viewing or has selected.
(function() {
    var RUNNING_DELAY = 3000;
    var IDLE_DELAY = 15000;
    var list = document.getElementById('ownmail-email-list');
    var notice = document.getElementById('ownmail-list-notice');
    var shown = notice.dataset.finishedAt;
    var due = false;
    var checking = false;
    var syncing = false;
    var misses = 0;
    var failure = '';
    var timer;
    // Each row as the server sent it, before the reader selected or opened it.
    var original = new WeakMap();

    function remember(rows) {
        Array.from(rows.children).forEach(function(row) { original.set(row, row.outerHTML); });
    }
    function isSelected(row) {
        return row.querySelector('input:checked, input:indeterminate') !== null;
    }
    function hasChanged(old, row) {
        return original.get(old) !== original.get(row);
    }
    // An open conversation closes only when a single message is left of it.
    function staysOpen(old, row) {
        return window.ownmailConversations.isOpen(old) && row.matches('.ownmail-conversation');
    }
    function byKey(rows, key) {
        return rows.find(function(row) { return row.dataset.row === key; });
    }

    // Not every browser anchors scrolling, so do it here and turn theirs off meanwhile.
    function holdPosition(before, after, change) {
        var root = document.documentElement;
        var top = before.getBoundingClientRect().top;
        root.style.overflowAnchor = 'none';
        change();
        window.scrollBy(0, after.getBoundingClientRect().top - top);
        requestAnimationFrame(function() { root.style.overflowAnchor = ''; });
    }
    function visibleTop() {
        return Math.max(0, document.querySelector('.ownmail-header').getBoundingClientRect().bottom);
    }
    function isScrolled() {
        return list.getBoundingClientRect().top < visibleTop();
    }

    function explain(text) {
        if (notice.textContent === text) return;
        function change() {
            notice.textContent = text;
            notice.hidden = !text;
        }
        if (isScrolled()) holdPosition(list, list, change);
        else change();
    }

    // Returns whether every change could be shown.
    function updateRows(fresh) {
        var current = Array.from(list.children);
        var updated = Array.from(fresh.children);
        // Leave a selected row as it is until it is no longer selected, even when its message is gone.
        var held = current.filter(function(row) {
            var update = byKey(updated, row.dataset.row);
            if (update && !hasChanged(row, update)) return false;
            return isSelected(row) || update && staysOpen(row, update) && !isLoaded(update);
        });
        var next = updated.filter(function(row) { return !byKey(held, row.dataset.row); }).map(function(row) {
            var old = byKey(current, row.dataset.row);
            if (!old) return row;
            if (!hasChanged(old, row)) return old;
            if (staysOpen(old, row)) window.ownmailConversations.show(row, true);
            return row;
        });
        held.forEach(function(row) {
            var below = current.slice(current.indexOf(row)).find(function(item) { return next.includes(item); });
            next.splice(below ? next.indexOf(below) : next.length, 0, row);
        });

        function change() {
            var focused = document.activeElement;
            var row = current.find(function(item) { return item.contains(focused); });
            var controls = 'a, button, input';
            var position = row && Array.from(row.querySelectorAll(controls)).indexOf(focused);
            current.forEach(function(item) { if (!next.includes(item)) item.remove(); });
            next.forEach(function(item, index) {
                if (list.children[index] !== item) list.insertBefore(item, list.children[index] || null);
            });
            var replacement = row && !next.includes(row) && byKey(next, row.dataset.row);
            var control = replacement && replacement.querySelectorAll(controls)[position];
            if (control) control.focus({preventScroll: true});
        }
        // At the top of the list, new mail simply appears.
        var anchor = isScrolled() && current.find(function(row) {
            var shownAs = byKey(next, row.dataset.row);
            return row.getBoundingClientRect().bottom > visibleTop() && shownAs &&
                (shownAs === row || staysOpen(row, shownAs));
        });
        if (anchor) holdPosition(anchor, byKey(next, anchor.dataset.row), change);
        else change();
        return !held.length;
    }

    function updateParts(page) {
        document.querySelectorAll('[data-list-part]').forEach(function(part) {
            var fresh = page.querySelector('[data-list-part="' + part.dataset.listPart + '"]');
            if (part.innerHTML !== fresh.innerHTML && !part.contains(document.activeElement)) part.innerHTML = fresh.innerHTML;
        });
    }

    async function refresh() {
        var page = new DOMParser().parseFromString(
            await window.ownmailRequest(location.pathname + location.search, {cache: 'no-store'}, 'text'), 'text/html');
        var fresh = page.getElementById('ownmail-email-list');
        if (!fresh) throw new Error('The server sent no message list.');
        remember(fresh);
        // Load the messages of open conversations first, so they stay open.
        await Promise.all(Array.from(fresh.children).filter(function(row) {
            var old = byKey(Array.from(list.children), row.dataset.row);
            return old && hasChanged(old, row) && staysOpen(old, row);
        }).map(window.ownmailConversations.load));
        var complete = updateRows(fresh);
        updateParts(page);
        document.getElementById('ownmail-select-all').parentElement.hidden = !list.children.length;
        updateToolbar();
        if (complete) shown = page.getElementById('ownmail-list-notice').dataset.finishedAt;
    }

    async function sync() {
        if (syncing || document.hidden) return;
        clearTimeout(timer);
        syncing = true;
        checking = due;
        due = false;
        var delay = IDLE_DELAY;
        try {
            var status = await (checking ?
                window.ownmailRequest('/downloads/check', {
                    method: 'POST', headers: {'Content-Type': 'application/json'}, body: '{}'
                }, 'json') :
                window.ownmailRequest('/downloads', {cache: 'no-store'}, 'json'));
            checking = false;
            if (status.finished_at && status.finished_at !== shown) await refresh();
            misses = 0;
            if (status.state === 'failed') failure = 'Could not refresh all mail. ' + status.failure_reason;
            if (status.state === 'succeeded') failure = '';
            explain(failure);
            if (status.running) delay = RUNNING_DELAY;
        } catch (error) {
            due = due || checking;
            checking = false;
            misses += 1;
            // One request often fails while a device reconnects after sleep.
            if (misses === 1) delay = RUNNING_DELAY;
            if (error.status === 401) {
                delay = null;
                explain('Could not refresh this list. You are signed out. Reload the page to sign in.');
            } else if (misses > 1) {
                explain('Could not refresh this list. Check the server connection.');
            }
        }
        syncing = false;
        if (delay !== null) timer = setTimeout(sync, delay);
    }

    function check() {
        // Returning to the page can fire several of the events below.
        if (!checking) due = true;
        sync();
    }

    remember(list);
    window.addEventListener('focus', check);
    window.addEventListener('pageshow', function(event) { if (event.persisted) check(); });
    document.addEventListener('visibilitychange', check);
    check();
})();
