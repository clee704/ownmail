// Settings that the browser keeps for itself: list density and theme.
(function() {
    var control = document.getElementById('ownmail-list-density');
    control.value = document.documentElement.dataset.listDensity;
    control.addEventListener('change', function() {
        try { localStorage.setItem('ownmail-list-density', this.value); } catch (error) {}
        applyListDensity(this.value);
    });
})();
(function() {
    var pref = localStorage.getItem('ownmail-theme') || 'auto';
    var radio = document.getElementById('theme-' + pref);
    if (radio) radio.checked = true;

    // Update localStorage when theme radio changes
    document.querySelectorAll('input[name="theme"]').forEach(function(r) {
        r.addEventListener('change', function() {
            localStorage.setItem('ownmail-theme', this.value);
            applyTheme();
        });
    });
})();
