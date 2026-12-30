/*
 * Fotos y documentos de una propiedad off-market en la ficha
 * (PLAN_PROPIEDADES_OFF_MARKET.md fase 3; plantilla properties/detail.html,
 * sección #off-market; rutas en web/routes/property_files.py).
 *
 *  - Visor: [data-viewer-open="{id de foto}"] abre #photoViewer en esa foto.
 *    Anterior / siguiente con los botones, las flechas del teclado o
 *    deslizando; Esc, la X o tocar fuera de la foto cierran (UI.openModal).
 *  - Subida: [data-file-trigger="{id del input}"] abre el selector; al elegir,
 *    se comprueba aquí número, tipo y tamaño (el servidor vuelve a validarlo
 *    todo) y se envía el formulario solo.
 *  - Orden: las flechas de cada foto (form[data-reorder]) mueven la foto en la
 *    página y guardan el orden completo con fetch; sin JS, el formulario
 *    mueve un puesto y recarga.
 *  - Borrar: [data-file-delete] abre #fileDeleteModal con su acción y texto.
 */
(function () {
    'use strict';

    // La ficha completa (#off-market) o la ficha comercial ([data-photo-root]), que solo usa el visor
    var root = document.getElementById('off-market') || document.querySelector('[data-photo-root]');
    if (!root) return;

    function show(el, on) { if (el) el.classList.toggle('hidden', !on); }

    // ---- Visor -------------------------------------------------------------

    var viewer = document.getElementById('photoViewer');
    var viewerImage = document.getElementById('photoViewerImage');
    var viewerCounter = document.getElementById('photoViewerCounter');
    var prevBtn = document.getElementById('photoViewerPrev');
    var nextBtn = document.getElementById('photoViewerNext');
    var stage = viewer ? viewer.querySelector('[data-viewer-stage]') : null;
    var current = 0;

    function photos() {
        return Array.prototype.slice.call(root.querySelectorAll('[data-photo-id]'));
    }

    function preload(item) {
        if (item && item.dataset.full) { var img = new Image(); img.src = item.dataset.full; }
    }

    function showPhoto(index) {
        var list = photos();
        if (!list.length || !viewerImage) return;
        current = (index + list.length) % list.length;
        var item = list[current];
        viewerImage.src = item.dataset.full;
        viewerImage.alt = item.dataset.alt || '';
        if (viewerCounter) viewerCounter.textContent = (current + 1) + ' de ' + list.length;
        show(prevBtn, list.length > 1);
        show(nextBtn, list.length > 1);
        if (list.length > 1) {
            preload(list[(current + 1) % list.length]);
            preload(list[(current - 1 + list.length) % list.length]);
        }
    }

    function isViewerOpen() {
        return !!viewer && !viewer.classList.contains('hidden');
    }

    root.addEventListener('click', function (e) {
        var opener = e.target.closest('[data-viewer-open]');
        if (!opener || !viewer) return;
        e.preventDefault();
        var list = photos();
        var index = 0;
        for (var i = 0; i < list.length; i++) {
            if (list[i].dataset.photoId === opener.dataset.viewerOpen) { index = i; break; }
        }
        showPhoto(index);
        window.UI.openModal('photoViewer', opener);
    });

    if (viewer) {
        prevBtn.addEventListener('click', function () { showPhoto(current - 1); });
        nextBtn.addEventListener('click', function () { showPhoto(current + 1); });

        // Tocar el fondo (fuera de la foto y de los botones) cierra
        stage.addEventListener('click', function (e) {
            if (e.target === stage) window.UI.closeModal('photoViewer');
        });

        document.addEventListener('keydown', function (e) {
            if (!isViewerOpen()) return;
            if (e.key === 'ArrowLeft') { e.preventDefault(); showPhoto(current - 1); }
            else if (e.key === 'ArrowRight') { e.preventDefault(); showPhoto(current + 1); }
        });

        // Deslizar en horizontal: anterior / siguiente
        var startX = null, startY = null;
        stage.addEventListener('touchstart', function (e) {
            startX = e.touches[0].clientX;
            startY = e.touches[0].clientY;
        }, { passive: true });
        stage.addEventListener('touchend', function (e) {
            if (startX === null) return;
            var dx = e.changedTouches[0].clientX - startX;
            var dy = e.changedTouches[0].clientY - startY;
            startX = null;
            if (Math.abs(dx) > 50 && Math.abs(dx) > Math.abs(dy)) showPhoto(current + (dx < 0 ? 1 : -1));
        });

        viewer.addEventListener('ui:modal-closed', function () { viewerImage.removeAttribute('src'); });
    }

    // ---- Subida ------------------------------------------------------------

    var TYPES = {
        photo: { ext: ['jpg', 'jpeg', 'png'], label: 'solo se admiten fotos JPG o PNG', one: 'foto', many: 'fotos' },
        document: { ext: ['pdf', 'jpg', 'jpeg', 'png'], label: 'solo se admiten documentos PDF, JPG o PNG', one: 'documento', many: 'documentos' }
    };

    function setStatus(el, tone, title, lines) {
        if (!el) return;
        el.className = 'mt-3 mb-3 rounded-xl border px-4 py-3 text-sm ' + (tone === 'error'
            ? 'border-red-200 bg-red-50 text-red-900'
            : 'border-blue-200 bg-blue-50 text-blue-900');
        el.setAttribute('role', tone === 'error' ? 'alert' : 'status');
        el.textContent = '';
        var p = document.createElement('p');
        p.className = 'font-semibold';
        p.textContent = title;
        el.appendChild(p);
        if (lines && lines.length) {
            var ul = document.createElement('ul');
            ul.className = 'mt-1 list-disc pl-5 text-xs space-y-0.5';
            lines.forEach(function (line) {
                var li = document.createElement('li');
                li.className = 'break-words';
                li.textContent = line;
                ul.appendChild(li);
            });
            el.appendChild(ul);
        }
    }

    root.addEventListener('click', function (e) {
        var trigger = e.target.closest('[data-file-trigger]');
        if (!trigger || trigger.disabled) return;
        var input = document.getElementById(trigger.dataset.fileTrigger);
        if (input) input.click();
    });

    root.querySelectorAll('form[data-upload-form]').forEach(function (form) {
        var input = form.querySelector('[data-upload-input]');
        var status = document.getElementById(form.dataset.status);
        var type = TYPES[form.dataset.kind];
        var maxFiles = parseInt(form.dataset.maxFiles, 10) || 10;
        var maxBytes = (parseInt(form.dataset.maxMb, 10) || 10) * 1024 * 1024;
        var room = parseInt(form.dataset.room, 10);
        var limit = parseInt(form.dataset.limit, 10);

        input.addEventListener('change', function () {
            var files = Array.prototype.slice.call(input.files || []);
            if (!files.length) return;
            var problems = [];
            if (files.length > maxFiles) {
                setStatus(status, 'error', 'Puedes subir como mucho ' + maxFiles + ' archivos de una vez (has elegido ' + files.length + ').',
                          ['Elige menos y repite para subir el resto.']);
                input.value = '';
                return;
            }
            if (files.length > room) {
                setStatus(status, 'error', room > 0
                    ? 'Solo caben ' + room + ' ' + (room === 1 ? type.one : type.many) + ' más (máximo ' + limit + ' por propiedad).'
                    : 'Ya hay ' + limit + ' ' + type.many + ', el máximo por propiedad.', []);
                input.value = '';
                return;
            }
            files.forEach(function (file) {
                var ext = (file.name.split('.').pop() || '').toLowerCase();
                if (type.ext.indexOf(ext) < 0) problems.push('«' + file.name + '»: ' + type.label);
                else if (file.size > maxBytes) problems.push('«' + file.name + '»: pesa más de ' + (maxBytes / 1048576) + ' MB');
                else if (!file.size) problems.push('«' + file.name + '»: el archivo está vacío');
            });
            if (problems.length) {
                setStatus(status, 'error', problems.length === 1 ? 'Este archivo no se puede subir:' : 'Estos archivos no se pueden subir:',
                          problems.concat(['No se ha subido nada: vuelve a elegir sin ellos.']));
                input.value = '';
                return;
            }
            setStatus(status, 'info', 'Subiendo ' + files.length + ' ' + (files.length === 1 ? type.one : type.many) + '…',
                      [type === TYPES.photo ? 'Se preparan las fotos y sus miniaturas; puede tardar unos segundos.' : '']
                          .filter(Boolean));
            root.querySelectorAll('[data-file-trigger="' + input.id + '"]').forEach(function (btn) {
                btn.disabled = true;
                btn.setAttribute('aria-busy', 'true');
            });
            form.submit();
        });
    });

    // ---- Orden de las fotos --------------------------------------------------

    var grid = document.getElementById('offMarketPhotoGrid');
    var orderStatus = document.getElementById('offMarketOrderStatus');
    var saving = Promise.resolve();

    function refreshArrows() {
        var list = photos();
        list.forEach(function (item, index) {
            var up = item.querySelector('[data-move="up"]');
            var down = item.querySelector('[data-move="down"]');
            if (up) up.disabled = index === 0;
            if (down) down.disabled = index === list.length - 1;
            // Los textos con el número de foto siguen al orden nuevo
            var n = String(index + 1);
            if (item.dataset.alt) item.dataset.alt = item.dataset.alt.replace(/^Foto \d+/, 'Foto ' + n);
            var open = item.querySelector('[data-viewer-open]');
            if (open) open.setAttribute('aria-label', 'Ver foto ' + n);
            var del = item.querySelector('[data-file-delete]');
            if (del) del.setAttribute('aria-label', 'Borrar foto ' + n);
        });
    }

    function saveOrder(form) {
        var ids = photos().map(function (item) { return item.dataset.photoId; });
        var body = new FormData();
        body.append('order', ids.join(','));
        saving = saving.then(function () {
            return fetch(form.action, {
                method: 'POST',
                body: body,
                credentials: 'same-origin',
                headers: { 'X-Requested-With': 'fetch' }
            }).then(function (response) {
                return response.json().catch(function () { return {}; }).then(function (data) {
                    if (!response.ok || !data.ok) throw new Error(data.error || 'No se pudo guardar el orden.');
                    show(orderStatus, false);
                });
            }).catch(function (error) {
                if (orderStatus) {
                    orderStatus.textContent = (error && error.message ? error.message : 'No se pudo guardar el orden.') + ' Recarga la página para ver el orden guardado.';
                    show(orderStatus, true);
                }
            });
        });
    }

    var lastSubmitter = null;
    if (grid) {
        grid.addEventListener('click', function (e) {
            var btn = e.target.closest('[data-move]');
            if (btn) lastSubmitter = btn;
        });
        grid.addEventListener('submit', function (e) {
            var form = e.target.closest('form[data-reorder]');
            if (!form || !window.fetch || !window.FormData) return;
            e.preventDefault();
            var btn = e.submitter || lastSubmitter;
            var direction = btn ? btn.dataset.move : null;
            var item = form.closest('[data-photo-id]');
            if (!item || !direction) return;
            if (direction === 'up' && item.previousElementSibling) {
                grid.insertBefore(item, item.previousElementSibling);
            } else if (direction === 'down' && item.nextElementSibling) {
                grid.insertBefore(item.nextElementSibling, item);
            } else {
                return;
            }
            refreshArrows();
            // El foco sigue en la misma flecha (o en la otra si esta quedó desactivada)
            var focusTarget = btn.disabled ? item.querySelector('[data-move="' + (direction === 'up' ? 'down' : 'up') + '"]') : btn;
            if (focusTarget && !focusTarget.disabled) focusTarget.focus();
            saveOrder(form);
        });
    }

    // ---- Borrar --------------------------------------------------------------

    var deleteForm = document.getElementById('fileDeleteForm');
    var deleteText = document.getElementById('fileDeleteText');
    var deleteTitle = document.getElementById('fileDeleteModalTitle');
    root.addEventListener('click', function (e) {
        var btn = e.target.closest('[data-file-delete]');
        if (!btn || !deleteForm) return;
        e.preventDefault();
        deleteForm.action = btn.dataset.action;
        if (deleteText) deleteText.textContent = btn.dataset.confirm || '';
        if (deleteTitle && btn.dataset.title) deleteTitle.textContent = btn.dataset.title;
        window.UI.openModal('fileDeleteModal', btn);
    });
})();
