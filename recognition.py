
"""Uma foto por pessoa: YuNet detecta/alinha; SFace extrai vetor de 128 valores.
Modelos são lidos como bytes pelo Python para não depender de caminhos ANSI do OpenCV.
"""

import base64
import binascii
import hashlib
from pathlib import Path
import threading

import cv2
import numpy as np


MODEL_ID = 'sface-2021dec-0ba9fbfa'

MODEL_HASHES = {
    'yunet.onnx': (
        '8f2383e4dd3cfbb4553ea8718107fc0423210dc964f9f4280604804ed2552fa4'
    ),
    'sface.onnx': (
        '0ba9fbfa01b5270c96627c4ef784da859931e02f04419c829e83484087c34e79'
    )
}


class FaceInputError(ValueError):
    """Captura que o usuário pode corrigir."""


class FaceSetupError(RuntimeError):
    """Modelos/pacotes ausentes ou danificados; não é falha de identidade."""


def jpeg_size(raw):
    if raw[:2] != b'\xff\xd8':
        raise FaceInputError(
            'Formato de foto inválido. Capture novamente.'
        )

    pos = 2

    while pos + 4 <= len(raw):
        if raw[pos] != 255:
            break

        while pos < len(raw) and raw[pos] == 255:
            pos += 1

        if pos >= len(raw):
            break

        marker = raw[pos]
        pos += 1

        if marker in (0xD8, 0xD9):
            continue

        size = int.from_bytes(
            raw[pos:pos + 2],
            'big'
        )

        if size < 2 or pos + size > len(raw):
            break

        if marker in (0xC0, 0xC1, 0xC2) and size >= 8:
            return (
                int.from_bytes(raw[pos + 5:pos + 7], 'big'),
                int.from_bytes(raw[pos + 3:pos + 5], 'big')
            )

        pos += size

    raise FaceInputError(
        'Não foi possível ler o formato da foto.'
    )


def decode_photo(data_url):
    if (
        not isinstance(data_url, str)
        or not data_url.startswith('data:image/jpeg;base64,')
        or len(data_url) > 2_000_000
    ):
        raise FaceInputError(
            'Capture ou escolha uma foto usando esta página.'
        )

    try:
        raw = base64.b64decode(
            data_url.split(',', 1)[1],
            validate=True
        )

    except (ValueError, binascii.Error) as exc:
        raise FaceInputError(
            'Foto inválida. Capture novamente.'
        ) from exc

    width, height = jpeg_size(raw)

    if not (120 <= width <= 1280 and 120 <= height <= 1280):
        raise FaceInputError(
            'Use uma foto entre 120 e 1280 pixels por dimensão.'
        )

    image = cv2.imdecode(
        np.frombuffer(raw, np.uint8),
        cv2.IMREAD_COLOR
    )

    if image is None:
        raise FaceInputError(
            'Foto não pôde ser decodificada.'
        )

    return image


def normalized(vector):
    vector = np.asarray(
        vector,
        dtype=np.float32
    ).reshape(-1)

    if (
        vector.size != 128
        or not np.isfinite(vector).all()
        or np.linalg.norm(vector) < 1e-8
    ):
        raise FaceSetupError(
            'Dados faciais inválidos. '
            'Refaça o cadastro facial indicado no diagnóstico.'
        )

    return vector / np.linalg.norm(vector)


def rank_candidates(embedding, rows):
    query = normalized(embedding)
    scores = []

    for row in rows:
        if row['model'] != MODEL_ID:
            raise FaceSetupError(
                'Há cadastro de outro modelo. '
                'Atualize os cadastros faciais.'
            )

        reference = normalized(
            np.frombuffer(
                row['embedding'],
                dtype='<f4'
            )
        )

        scores.append(
            (
                float(
                    np.clip(
                        np.dot(query, reference),
                        -1,
                        1
                    )
                ),
                row['person_id']
            )
        )

    return sorted(scores, reverse=True)


def identify(embedding, rows, threshold=0.50, margin=0.08):
    scores = rank_candidates(embedding, rows)

    if not scores:
        return None, None, 'Nenhum rosto cadastrado'

    score, person_id = scores[0]

    if score < threshold:
        return None, score, 'Rosto não reconhecido'

    if len(scores) > 1 and score - scores[1][0] < margin:
        return (
            None,
            score,
            'Identificação ambígua; procure a administração'
        )

    return person_id, score, 'Pessoa identificada'


class FaceEngine:
    """Mantém modelos em memória; trava serializa chamadas ao DNN compartilhado."""

    def __init__(self, model_dir=None):
        self.directory = Path(
            model_dir or Path(__file__).with_name('models')
        )

        self.lock = threading.RLock()
        self.detector = None
        self.recognizer = None

    def load(self):
        with self.lock:
            if self.detector is not None:
                return

            buffers = {}

            for name, expected in MODEL_HASHES.items():
                try:
                    raw = (self.directory / name).read_bytes()

                except OSError as exc:
                    raise FaceSetupError(
                        'Modelo facial ausente. '
                        'Extraia o ZIP completo e execute diagnostico_windows.bat.'
                    ) from exc

                if hashlib.sha256(raw).hexdigest() != expected:
                    raise FaceSetupError(
                        'Modelo facial incompleto ou alterado. '
                        'Extraia novamente a pasta models do ZIP.'
                    )

                buffers[name] = np.frombuffer(
                    raw,
                    np.uint8
                )

            try:
                empty = np.empty(0, np.uint8)

                detector = cv2.FaceDetectorYN.create(
                    'onnx',
                    buffers['yunet.onnx'],
                    empty,
                    (640, 480),
                    0.85,
                    0.3,
                    5000
                )

                recognizer = cv2.FaceRecognizerSF.create(
                    'onnx',
                    buffers['sface.onnx'],
                    empty
                )

            except (cv2.error, AttributeError) as exc:
                raise FaceSetupError(
                    'OpenCV incompatível. '
                    'Execute setup_windows.bat para reparar as dependências.'
                ) from exc

            self.detector, self.recognizer = detector, recognizer

    def prepare(self, data_url):
        image = decode_photo(data_url)

        with self.lock:
            self.load()

            self.detector.setInputSize(
                (image.shape[1], image.shape[0])
            )

            _, faces = self.detector.detect(image)

            if faces is None or len(faces) != 1:
                raise FaceInputError(
                    'Mantenha exatamente um rosto visível, '
                    'de frente e bem iluminado.'
                )

            face = faces[0]

            if min(face[2], face[3]) < 90:
                raise FaceInputError(
                    'Aproxime o rosto da câmera e capture novamente.'
                )

            aligned = self.recognizer.alignCrop(
                image,
                face
            )

            gray = cv2.cvtColor(
                aligned,
                cv2.COLOR_BGR2GRAY
            )

            if (
                gray.mean() < 35
                or gray.mean() > 230
                or gray.std() < 12
                or cv2.Laplacian(
                    gray,
                    cv2.CV_64F
                ).var() < 25
            ):
                raise FaceInputError(
                    'Foto escura, estourada ou sem nitidez. '
                    'Ajuste a luz e capture novamente.'
                )

            embedding = normalized(
                self.recognizer.feature(aligned)
            )

            ok, png = cv2.imencode(
                '.png',
                aligned
            )

            if not ok:
                raise FaceSetupError(
                    'Não foi possível preparar a foto para armazenamento.'
                )

            return (
                png.tobytes(),
                embedding.astype('<f4').tobytes()
            )

    def check(self):
        """Inclui inferência vazia e extração sintética; não é teste de precisão."""

        with self.lock:
            self.load()

            self.detector.setInputSize((320, 320))

            self.detector.detect(
                np.zeros(
                    (320, 320, 3),
                    np.uint8
                )
            )

            normalized(
                self.recognizer.feature(
                    np.full(
                        (112, 112, 3),
                        127,
                        np.uint8
                    )
                )
            )

        return 'Modelos íntegros; detecção e extração executadas.'
