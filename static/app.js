
'use strict';

/* =========================================================
   1. CONFIRMAÇÃO DE AÇÕES
   ========================================================= */

document.querySelectorAll('form[data-confirm]').forEach(form => {

    form.addEventListener('submit', event => {

        const message = form.dataset.confirm;

        if (message && !window.confirm(message)) {
            event.preventDefault();
        }

    });

});


/* =========================================================
   2. CONTROLE DE PRAZO INDETERMINADO
   ========================================================= */

const noExpiry = document.getElementById('no-expiry');
const menuToggle = document.querySelector('.mobile-menu-toggle');
const sidebarBackdrop = document.querySelector('.sidebar-backdrop');

function setMobileMenuOpen(open) {

    document.body.classList.toggle('sidebar-open', open);

    if (menuToggle) {
        menuToggle.setAttribute('aria-expanded', String(open));
        menuToggle.setAttribute('aria-label', open ? 'Fechar menu' : 'Abrir menu');
    }

    if (sidebarBackdrop) {
        sidebarBackdrop.hidden = !open;
    }

}

function adjustDates() {

    const dateInputs = document.querySelectorAll(
        'input[type="datetime-local"]'
    );

    const indefinite = Boolean(noExpiry?.checked);

    dateInputs.forEach(input => {

        input.disabled = indefinite;
        input.required = !indefinite;

    });

}


/* =========================================================
   3. INICIALIZAÇÃO
   ========================================================= */

function initializeApp() {

    if (noExpiry) {
        adjustDates();
        noExpiry.addEventListener('change', adjustDates);
    }

    if (menuToggle && sidebarBackdrop) {
        menuToggle.addEventListener('click', () => {
            setMobileMenuOpen(!document.body.classList.contains('sidebar-open'));
        });

        sidebarBackdrop.addEventListener('click', () => {
            setMobileMenuOpen(false);
        });

        document.querySelectorAll('#main-sidebar nav a').forEach(link => {
            link.addEventListener('click', () => setMobileMenuOpen(false));
        });

        document.addEventListener('keydown', event => {
            if (event.key === 'Escape') {
                setMobileMenuOpen(false);
            }
        });

        window.addEventListener('resize', () => {
            if (window.innerWidth > 760) {
                setMobileMenuOpen(false);
            }
        });
    }

}


/* =========================================================
   4. EXECUÇÃO
   ========================================================= */

if (document.readyState === 'loading') {

    document.addEventListener(
        'DOMContentLoaded',
        initializeApp,
        { once: true }
    );

} else {

    initializeApp();

}
