// Expand conversation rows in place. Messages load on first expansion, so a
// page of long conversations stays small.
(function() {
    var list = document.getElementById('ownmail-email-list');
    var loading = new WeakMap();

    function load(conversation) {
        if (isLoaded(conversation)) return Promise.resolve();
        if (loading.has(conversation)) return loading.get(conversation);
        var row = conversation.querySelector('.ownmail-email-row');
        var status = document.getElementById('ownmail-loading-status');
        // Fast responses need no feedback.
        var timer = setTimeout(function() {
            row.classList.add('ownmail-loading');
            status.textContent = 'Opening conversation';
        }, 200);
        var request = window.ownmailRequest(conversation.dataset.url).then(function(response) {
            return response.text();
        }).then(function(markup) {
            conversation.querySelector('.ownmail-conversation-panel').innerHTML = markup;
            if (conversation.querySelector('.ownmail-email-checkbox input').checked) {
                messageCheckboxes(conversation).forEach(function(cb) { cb.checked = cb.hasAttribute('data-matches'); });
            }
            updateToolbar();
        }).finally(function() {
            clearTimeout(timer);
            row.classList.remove('ownmail-loading');
            status.textContent = '';
            loading.delete(conversation);
        });
        loading.set(conversation, request);
        return request;
    }

    function show(conversation, expanded) {
        conversation.querySelector('.ownmail-conversation-panel').hidden = !expanded;
        conversation.querySelector('.ownmail-conversation-toggle').setAttribute('aria-expanded', String(expanded));
    }

    function expand(conversation) {
        return load(conversation).then(function() { show(conversation, true); }, function() {
            window.ownmailConnectionError('Could not open this conversation. Check the server connection and retry.');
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
        expanded: function() {
            return Array.from(list.querySelectorAll('.ownmail-conversation:has([aria-expanded="true"])')).map(
                function(conversation) { return conversation.dataset.conversation; });
        },
        expand: function(ids) {
            return Promise.all(Array.from(list.querySelectorAll('.ownmail-conversation')).filter(function(conversation) {
                return ids.includes(conversation.dataset.conversation);
            }).map(expand));
        }
    };
})();
