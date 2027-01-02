// Expand conversation rows in place. Messages load on first expansion, so a
// page of long conversations stays small.
(function() {
    var list = document.getElementById('ownmail-email-list');
    var loading = new WeakMap();

    function load(conversation) {
        if (isLoaded(conversation)) return Promise.resolve();
        if (loading.has(conversation)) return loading.get(conversation);
        var request = window.ownmailRequest(conversation.dataset.url, undefined, 'text').then(function(markup) {
            conversation.querySelector('.ownmail-conversation-panel').innerHTML = markup;
            if (conversation.querySelector('.ownmail-email-checkbox input').checked) {
                messageCheckboxes(conversation).forEach(function(cb) { cb.checked = cb.hasAttribute('data-matches'); });
            }
            updateToolbar();
        }).finally(function() { loading.delete(conversation); });
        loading.set(conversation, request);
        return request;
    }

    function show(conversation, expanded) {
        conversation.querySelector('.ownmail-conversation-panel').hidden = !expanded;
        conversation.querySelector('.ownmail-conversation-toggle').setAttribute('aria-expanded', String(expanded));
    }

    function expand(conversation) {
        var row = conversation.querySelector('.ownmail-email-row');
        var status = document.getElementById('ownmail-loading-status');
        // Fast responses need no feedback.
        var timer = setTimeout(function() {
            row.classList.add('ownmail-loading');
            status.textContent = 'Opening conversation';
        }, 200);
        return load(conversation).then(function() { show(conversation, true); }, function(error) {
            window.ownmailConnectionError(error.status === 503
                ? 'Finding the matches in this conversation took too long. Shorten the search and retry.'
                : 'Could not open this conversation. Check the server connection and retry.');
        }).finally(function() {
            clearTimeout(timer);
            row.classList.remove('ownmail-loading');
            status.textContent = '';
        });
    }

    list.addEventListener('click', function(event) {
        var toggle = event.target.closest('.ownmail-conversation-toggle');
        if (!toggle) return;
        var conversation = toggle.closest('.ownmail-conversation');
        if (toggle.getAttribute('aria-expanded') === 'true') show(conversation, false);
        else expand(conversation);
    });

    window.ownmailConversations = {
        load: load,
        show: show,
        // A row still loading its messages is about to open.
        isOpen: function(conversation) {
            return loading.has(conversation) || conversation.matches(':has([aria-expanded="true"])');
        },
        expanded: function() {
            return Array.from(list.querySelectorAll('.ownmail-conversation:has([aria-expanded="true"])')).map(
                function(conversation) { return conversation.dataset.row; });
        },
        expand: function(ids) {
            return Promise.all(Array.from(list.querySelectorAll('.ownmail-conversation')).filter(function(conversation) {
                return ids.includes(conversation.dataset.row);
            }).map(expand));
        }
    };
})();
