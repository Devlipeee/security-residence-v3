
'use strict';

/* =========================================================
   1. ELEMENTOS DA PÁGINA
   ========================================================= */

const root = document.getElementById('camera-app');

if (root) {

    const video = document.getElementById('video');
    const canvas = document.getElementById('canvas');

    const start = document.getElementById('start-camera');
    const stop = document.getElementById('stop-camera');

    const capture = document.getElementById('capture');

    // Compatibilidade com os dois nomes utilizados anteriormente.
    const save = document.getElementById('save-faces')
        || document.getElementById('save-face');

    const check = document.getElementById('check-access');

    const file = document.getElementById('photo-file');
    const preview = document.getElementById('preview');
    const clear = document.getElementById('clear-photo');

    const result = document.getElementById('result');

    const acknowledged = document.getElementById('acknowledged');
    const area = document.getElementById('area');

    const cameraState = document.getElementById('camera-state');
    const cameraHint = document.getElementById('camera-hint');
    const cameraStatus = document.getElementById('camera-status');
    const previewEmpty = document.getElementById('preview-empty');

    let stream = null;
    let photo = null;
    let busy = false;
    let requestController = null;


/* =========================================================
   2. MENSAGENS E ESTADO
   ========================================================= */

    function message(text, kind = 'error') {

        if (!result) return;

        result.textContent = text;
        result.className = 'notice ' + kind;
    }


    function controls() {

        const cameraActive = Boolean(stream);

        if (start) {
            start.disabled = cameraActive || busy;
        }

        if (stop) {
            stop.disabled = !cameraActive || busy;
        }

        if (capture) {
            capture.disabled = !cameraActive || busy;
        }

        if (save) {
            save.disabled = !photo || busy;
        }

        if (check) {
            check.disabled = !cameraActive || busy || !area?.value;
        }

        if (clear) {
            clear.disabled = busy || !photo;
        }

        if (file) {
            file.disabled = busy;
        }
    }


/* =========================================================
   3. CONTROLE DA CÂMERA
   ========================================================= */

    function shutdown() {

        if (stream) {
            stream.getTracks().forEach(track => {
                track.stop();
            });
        }

        stream = null;

        if (video) {
            video.pause();
            video.srcObject = null;
        }

        if (cameraState) {
            cameraState.textContent = 'Câmera desligada';
        }

        if (cameraHint) {
            cameraHint.hidden = false;
        }

        if (cameraStatus) {
            cameraStatus.textContent = 'A câmera está desligada.';
        }

        controls();
    }


    async function startCamera() {

        if (busy || stream) return;

        busy = true;
        controls();

        try {

            if (!navigator.mediaDevices?.getUserMedia) {
                throw new Error(
                    'A câmera exige HTTPS ou acesso local por 127.0.0.1.'
                );
            }

            const newStream =
                await navigator.mediaDevices.getUserMedia({
                    video: {
                        width: { ideal: 640 },
                        height: { ideal: 480 },
                        facingMode: 'user'
                    },
                    audio: false
                });

            if (!root.isConnected) {
                newStream.getTracks().forEach(track => track.stop());
                return;
            }

            stream = newStream;

            video.srcObject = stream;

            await video.play();

            if (cameraState) {
                cameraState.textContent = 'Câmera ativa';
            }

            if (cameraHint) {
                cameraHint.hidden = true;
            }

            if (cameraStatus) {
                cameraStatus.textContent =
                    'Mantenha um rosto de frente, próximo e bem iluminado.';
            }

            stream.getVideoTracks().forEach(track => {
                track.addEventListener('ended', shutdown, { once: true });
            });

            message('Câmera ativada com sucesso.', 'success');

        } catch (error) {

            shutdown();

            let text = 'Não foi possível abrir a câmera.';

            if (error.name === 'NotAllowedError') {
                text = 'Permita o acesso à câmera nas configurações do navegador.';
            } else if (error.name === 'NotFoundError') {
                text = 'Nenhuma câmera foi encontrada.';
            } else if (error.name === 'NotReadableError') {
                text = 'A câmera está sendo utilizada por outro aplicativo.';
            } else if (error.name === 'OverconstrainedError') {
                text = 'A câmera não suporta a configuração solicitada.';
            } else if (error.name === 'Error') {
                text = error.message;
            }

            message(text);

        } finally {

            busy = false;
            controls();
        }
    }


    start?.addEventListener('click', startCamera);

    stop?.addEventListener('click', shutdown);


/* =========================================================
   4. PREPARAÇÃO DA IMAGEM
   ========================================================= */

    function toPhoto(source, width, height) {

        if (!canvas || !source || !width || !height) {
            throw new Error('Imagem inválida.');
        }

        const scale = Math.min(
            1,
            960 / Math.max(width, height)
        );

        const newWidth = Math.round(width * scale);
        const newHeight = Math.round(height * scale);

        if (newWidth < 120 || newHeight < 120) {
            throw new Error(
                'A imagem precisa ter pelo menos 120 pixels por dimensão.'
            );
        }

        canvas.width = newWidth;
        canvas.height = newHeight;

        const context = canvas.getContext('2d');

        if (!context) {
            throw new Error('Não foi possível preparar a imagem.');
        }

        context.drawImage(
            source,
            0,
            0,
            newWidth,
            newHeight
        );

        return canvas.toDataURL('image/jpeg', 0.90);
    }


    function snapshot() {

        if (!stream || !video?.videoWidth) {
            throw new Error('Aguarde a câmera exibir a imagem.');
        }

        return toPhoto(
            video,
            video.videoWidth,
            video.videoHeight
        );
    }


/* =========================================================
   5. PRÉ-VISUALIZAÇÃO
   ========================================================= */

    function selectPhoto(value) {

        if (!value) {
            throw new Error('Nenhuma imagem foi selecionada.');
        }

        photo = value;

        if (preview) {
            preview.src = value;
            preview.hidden = false;
        }

        if (previewEmpty) {
            previewEmpty.hidden = true;
        }

        controls();

        message(
            'Foto selecionada. Confira a prévia antes de continuar.',
            'success'
        );
    }


    capture?.addEventListener('click', () => {

        try {

            selectPhoto(snapshot());

        } catch (error) {

            message(error.message);
        }
    });


/* =========================================================
   6. LIMPEZA DA IMAGEM
   ========================================================= */

    clear?.addEventListener('click', () => {

        if (busy) return;

        photo = null;

        if (preview) {
            preview.hidden = true;
            preview.removeAttribute('src');
        }

        if (previewEmpty) {
            previewEmpty.hidden = false;
        }

        if (file) {
            file.value = '';
        }

        controls();

        message(
            'Seleção descartada. O cadastro anterior foi preservado.',
            'success'
        );
    });


/* =========================================================
   7. SELEÇÃO DE ARQUIVO
   ========================================================= */

    file?.addEventListener('change', async () => {

        const selected = file.files?.[0];

        if (!selected || busy) return;

        const allowedTypes = [
            'image/jpeg',
            'image/png'
        ];

        if (
            !allowedTypes.includes(selected.type) ||
            selected.size > 5 * 1024 * 1024
        ) {

            message('Escolha uma imagem JPG ou PNG de até 5 MB.');

            file.value = '';
            return;
        }

        busy = true;
        controls();

        const url = URL.createObjectURL(selected);

        try {

            const image = new Image();

            image.src = url;

            await image.decode();

            selectPhoto(
                toPhoto(image, image.width, image.height)
            );

        } catch (error) {

            message(
                error.message || 'Não foi possível carregar esta imagem.'
            );

            file.value = '';

        } finally {

            URL.revokeObjectURL(url);

            busy = false;
            controls();
        }
    });


/* =========================================================
   8. TOKEN CSRF — CORRIGIDO
   ========================================================= */

    function getCsrfToken() {

        const meta = document.querySelector(
            'meta[name="csrf-token"]'
        );

        const hidden = document.querySelector(
            'input[name="csrf"]'
        );

        const token = meta?.content || hidden?.value;

        if (!token) {
            throw new Error(
                'Token de segurança não encontrado. Atualize a página.'
            );
        }

        return token;
    }


/* =========================================================
   9. REQUISIÇÕES AO SERVIDOR
   ========================================================= */

    async function post(url, body) {

        const controller = new AbortController();

        requestController = controller;

        const timer = setTimeout(() => {
            controller.abort();
        }, 30000);

        try {

            const response = await fetch(url, {

                method: 'POST',

                headers: {
                    'Content-Type': 'application/json',
                    'X-CSRF-Token': getCsrfToken()
                },

                credentials: 'same-origin',

                body: JSON.stringify(body),

                signal: controller.signal
            });

            const text = await response.text();

            let data;

            try {

                data = JSON.parse(text);

            } catch {

                throw new Error(
                    'Resposta inválida do servidor. Atualize a página e consulte o diagnóstico.'
                );
            }

            if (!response.ok) {

                throw new Error(
                    data.error || 'Operação não concluída.'
                );
            }

            return data;

        } finally {

            clearTimeout(timer);

            if (requestController === controller) {
                requestController = null;
            }
        }
    }


/* =========================================================
   10. CADASTRO FACIAL
   ========================================================= */

    save?.addEventListener('click', async () => {

        if (busy) return;

        if (!photo) {
            return message('Capture ou selecione uma fotografia.');
        }

        if (!acknowledged?.checked) {

            return message(
                'Confirme que informou à pessoa a finalidade da coleta.'
            );
        }

        const personId = root.dataset.personId;

        if (!personId || !/^\d+$/.test(personId)) {
            return message('Identificador da pessoa inválido.');
        }

        busy = true;
        controls();

        message(
            'Validando a imagem e processando o cadastro facial...',
            ''
        );

        try {

            const data = await post(
                `/api/faces/${encodeURIComponent(personId)}`,
                {
                    frame: photo,
                    acknowledged: true
                }
            );

            photo = null;

            if (preview) {
                preview.hidden = false;

                if (data.photo_url) {
                    preview.src = data.photo_url;
                }
            }

            if (previewEmpty) {
                previewEmpty.hidden = true;
            }

            if (file) {
                file.value = '';
            }

            message(
                data.message || 'Cadastro facial processado.',
                'success'
            );

        } catch (error) {

            message(
                error.name === 'AbortError'
                    ? 'Tempo limite atingido. Confira o cadastro antes de repetir a operação.'
                    : error.message
            );

        } finally {

            busy = false;
            controls();
        }
    });


/* =========================================================
   11. VERIFICAÇÃO DE ACESSO
   ========================================================= */

    check?.addEventListener('click', async () => {

        if (busy) return;

        if (!stream) {
            return message('Ative a câmera antes de verificar o acesso.');
        }

        if (!area?.value) {
            return message('Selecione uma área de acesso.');
        }

        let frame;

        try {

            frame = snapshot();

        } catch (error) {

            return message(error.message);
        }

        busy = true;
        controls();

        message(
            'Verificando a identificação e as permissões cadastradas...',
            ''
        );

        try {

            const data = await post(
                '/api/access',
                {
                    frame: frame,
                    area_id: area.value
                }
            );

            const person = data.person
                ? data.person + '. '
                : '';

            const reason = data.reason || data.message || '';

            message(
                `${data.message || 'Verificação concluída.'} ${person}${reason}`,
                data.allowed === true ? 'success' : 'error'
            );

        } catch (error) {

            message(
                error.name === 'AbortError'
                    ? 'Resultado não confirmado. Consulte o histórico antes de repetir.'
                    : 'Verificação não concluída. ' + error.message
            );

        } finally {

            busy = false;
            controls();
        }
    });


/* =========================================================
   12. ATUALIZAÇÃO DA ÁREA
   ========================================================= */

    area?.addEventListener('change', controls);


/* =========================================================
   13. ENCERRAMENTO SEGURO
   ========================================================= */

    window.addEventListener('pagehide', () => {

        shutdown();

    });


/* =========================================================
   14. ESTADO INICIAL
   ========================================================= */

    shutdown();

    controls();

}
