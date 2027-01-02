// Offer sorting by relevance only for a search with words, and apply a new order at once.
(function() {
    var input = document.getElementById('search-input');
    var relevance = document.getElementById('relevance-option');
    function updateRelevance() {
        var terms = input.value.trim()
            .replace(/-?\b(before|after):[\d/-]+/gi, '')
            .replace(/\b(label|tag):\S+\b/gi, '')
            .replace(/\bis:(active|archived)\b/gi, '')
            .replace(/\bAND\b/gi, '').trim();
        relevance.disabled = !terms;
        if (!terms && relevance.checked) document.querySelector('input[name="sort"][value="date_desc"]').checked = true;
    }
    input.addEventListener('input', updateRelevance);
    updateRelevance();
    document.querySelectorAll('input[name="sort"]').forEach(function(option) {
        option.addEventListener('change', function() {
            document.getElementById('ownmail-list-menu').open = false;
            document.getElementById('ownmail-search-form').requestSubmit();
        });
    });
})();
