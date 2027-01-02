// Select messages in a list, and keep the toolbar in step with the selection.
var lastChecked = null;

// A conversation row stands for the messages its search matched. Once its
// messages are loaded, their own checkboxes hold the selection and the row's
// checkbox summarizes them.
function enabledCheckboxes() {
    return Array.from(document.querySelectorAll('.ownmail-email-checkbox input:not(:disabled)'));
}
function messageCheckboxes(conversation) {
    return Array.from(conversation.querySelectorAll('.ownmail-conversation-message input:not(:disabled)'));
}
function summarizedConversation(cb) {
    return cb.closest('.ownmail-conversation-message') ? null : cb.closest('.ownmail-conversation');
}
function isLoaded(conversation) {
    return conversation.querySelector('.ownmail-conversation-messages') !== null;
}
function selectedIds() {
    var ids = [];
    enabledCheckboxes().forEach(function(cb) {
        var conversation = summarizedConversation(cb);
        if (cb.checked && !(conversation && isLoaded(conversation))) ids = ids.concat(cb.value.split(','));
    });
    return ids;
}
function setChecked(cb, checked) {
    var conversation = summarizedConversation(cb);
    cb.checked = checked;
    cb.indeterminate = false;
    if (conversation) {
        messageCheckboxes(conversation).forEach(function(message) {
            message.checked = checked && message.hasAttribute('data-matches');
        });
    }
}
function summarizeConversation(conversation) {
    var messages = messageCheckboxes(conversation);
    var selected = messages.filter(function(cb) { return cb.checked; });
    var matching = messages.filter(function(cb) { return cb.hasAttribute('data-matches'); });
    var summary = conversation.querySelector('.ownmail-email-checkbox input');
    summary.checked = matching.length > 0 && selected.length === matching.length &&
        matching.every(function(cb) { return cb.checked; });
    summary.indeterminate = selected.length > 0 && !summary.checked;
}
function updateToolbar() {
    var selected = selectedIds().length;
    var rows = enabledCheckboxes().filter(function(cb) { return !cb.closest('.ownmail-conversation-message'); });
    var actions = document.getElementById('ownmail-toolbar-actions');
    var unit = document.getElementById('ownmail-selected-unit');
    document.getElementById('ownmail-selected-count').textContent = selected;
    if (unit) unit.textContent = selected === 1 ? 'message' : 'messages';
    var selecting = selected > 0;
    actions.hidden = !selecting;
    document.getElementById('ownmail-selection-count').hidden = !selecting;
    document.getElementById('ownmail-list-controls').hidden = selecting;
    document.getElementById('ownmail-refresh-results').hidden = selecting;
    document.getElementById('ownmail-toolbar').classList.toggle('ownmail-selecting', selecting);
    document.getElementById('ownmail-email-list').classList.toggle('ownmail-selecting', selecting);
    var selectAll = document.getElementById('ownmail-select-all');
    if (selectAll) {
        selectAll.checked = rows.length > 0 && rows.every(function(cb) { return cb.checked; });
        selectAll.indeterminate = selecting && !selectAll.checked;
    }
}
function onCheckboxChange(event, cb) {
    if (event.shiftKey && lastChecked && lastChecked !== cb) {
        var visible = enabledCheckboxes().filter(function(box) { return !box.closest('[hidden]'); });
        var ends = [visible.indexOf(lastChecked), visible.indexOf(cb)].sort(function(a, b) { return a - b; });
        if (ends[0] >= 0) {
            visible.slice(ends[0], ends[1] + 1).forEach(function(box) { setChecked(box, cb.checked); });
        }
    }
    setChecked(cb, cb.checked);
    document.querySelectorAll('.ownmail-conversation').forEach(function(conversation) {
        if (isLoaded(conversation)) summarizeConversation(conversation);
    });
    lastChecked = cb;
    updateToolbar();
}
function toggleSelectAll(selectAllCb) {
    enabledCheckboxes().forEach(function(cb) {
        if (!cb.closest('.ownmail-conversation-message')) setChecked(cb, selectAllCb.checked);
    });
    updateToolbar();
}
function clearSelection() {
    enabledCheckboxes().forEach(function(cb) { setChecked(cb, false); });
    var selectAll = document.getElementById('ownmail-select-all');
    if (selectAll) selectAll.checked = false;
    lastChecked = null;
    updateToolbar();
    if (selectAll) selectAll.focus();
}

(function() {
    var list = document.getElementById('ownmail-email-list');
    var mobile = window.matchMedia('(max-width: 600px)');
    var press = null;
    var holdTimer = null;
    var suppressedRow = null;
    var suppressionTimer = null;

    function cancelPress() {
        clearTimeout(holdTimer);
        press = null;
        clearSuppression();
    }
    function clearSuppression() {
        clearTimeout(suppressionTimer);
        suppressedRow = null;
    }
    list.addEventListener('touchstart', function(event) {
        cancelPress();
        if (!mobile.matches || event.touches.length !== 1) return;
        var row = event.target.closest('.ownmail-email-row');
        if (!row || event.target.closest('.ownmail-email-checkbox')) return;
        var checkbox = row.querySelector('input[type="checkbox"]');
        if (checkbox.disabled) return;
        var touch = event.touches[0];
        press = {row: row, checkbox: checkbox, id: touch.identifier, x: touch.clientX, y: touch.clientY};
        holdTimer = setTimeout(function() {
            if (press.checkbox.disabled) return;
            press.checkbox.checked = true;
            onCheckboxChange({}, press.checkbox);
            suppressedRow = press.row;
        }, 500);
    }, {passive: true});
    document.addEventListener('touchstart', function(event) {
        if (event.touches.length !== 1) cancelPress();
    }, {passive: true});
    document.addEventListener('touchmove', function(event) {
        if (!press) return;
        var touch = event.touches[0];
        if (event.touches.length !== 1 || touch.identifier !== press.id ||
                Math.hypot(touch.clientX - press.x, touch.clientY - press.y) > 10) {
            cancelPress();
        }
    }, {passive: true});
    document.addEventListener('touchend', function(event) {
        if (press && suppressedRow === press.row) {
            event.preventDefault();
            suppressionTimer = setTimeout(clearSuppression, 1000);
        }
        clearTimeout(holdTimer);
        press = null;
    }, {passive: false});
    document.addEventListener('touchcancel', cancelPress, {passive: true});
    document.addEventListener('pointercancel', cancelPress, {passive: true});
    document.addEventListener('scroll', cancelPress, {capture: true, passive: true});
    window.addEventListener('blur', cancelPress);
    mobile.addEventListener('change', cancelPress);
    list.addEventListener('contextmenu', function(event) {
        if (mobile.matches && event.target.closest('.ownmail-email-row')) event.preventDefault();
    });
    list.addEventListener('click', function(event) {
        if (suppressedRow && suppressedRow.contains(event.target)) {
            event.preventDefault();
            event.stopImmediatePropagation();
            clearSuppression();
        }
    }, true);
    // Rows arrive later too, when a conversation opens or the list refreshes.
    list.addEventListener('click', function(event) {
        var checkbox = event.target.closest('.ownmail-email-checkbox input');
        if (checkbox) onCheckboxChange(event, checkbox);
    });
    document.getElementById('ownmail-select-all').addEventListener('change', function() { toggleSelectAll(this); });
    document.getElementById('ownmail-refresh-results').addEventListener('click', function() { location.reload(); });
    document.querySelector('[data-list-action="clear"]').addEventListener('click', clearSelection);
})();
