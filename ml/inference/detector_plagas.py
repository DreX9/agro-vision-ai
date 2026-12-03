"""Módulo de inferencia para detección de plagas y salud foliar usando ONNX Runtime."""
import ast
import io
import time
from pathlib import Path
from typing import Dict, List, Optional, Tuple

import numpy as np
import onnxruntime as ort
from PIL import Image, ImageOps

from api.core.config import settings
from api.schemas.diagnostico_schema import (
    BoundingBoxDto,
    DeteccionPlagaDto,
    DiagnosticoRespuestaDto,
)
from ml.inference.traductor_plagas import (
    generar_recomendaciones_agronomicas,
    traducir_clase_a_espanol,
)

INPUT_SIZE = 640

CLASES_POR_DEFECTO: Dict[int, str] = {
    0: "Apple Scab Leaf",
    1: "Apple leaf",
    2: "Apple rust leaf",
    3: "Bell_pepper leaf",
    4: "Bell_pepper leaf spot",
    5: "Blueberry leaf",
    6: "Cherry leaf",
    7: "Corn Gray leaf spot",
    8: "Corn leaf blight",
    9: "Corn rust leaf",
    10: "Peach leaf",
    11: "Potato leaf",
    12: "Potato leaf early blight",
    13: "Potato leaf late blight",
    14: "Raspberry leaf",
    15: "Soyabean leaf",
    16: "Squash Powdery mildew leaf",
    17: "Strawberry leaf",
    18: "Tomato Early blight leaf",
    19: "Tomato Septoria leaf spot",
    20: "Tomato leaf",
    21: "Tomato leaf bacterial spot",
    22: "Tomato leaf late blight",
    23: "Tomato leaf mosaic virus",
    24: "Tomato leaf yellow virus",
    25: "Tomato mold leaf",
    26: "Tomato two spotted spider mites leaf",
    27: "grape leaf",
    28: "grape leaf black rot",
}


class DetectorPlagas:
    """Clase para ejecutar inferencia de visión computacional sobre imágenes con ONNX Runtime."""

    def __init__(self, ruta_modelo: str = settings.MODELO_YOLO_PATH) -> None:
        """Inicializa el detector con la ruta configurada en entorno."""
        self.ruta_modelo = ruta_modelo
        self._sesion: Optional[ort.InferenceSession] = None
        self._input_name: str = "images"
        self._nombres_clases: Dict[int, str] = dict(CLASES_POR_DEFECTO)

    def _resolver_ruta_onnx(self) -> Path:
        """Resuelve la ruta al archivo .onnx, priorizando el modelo ONNX si se configuró .pt."""
        ruta = Path(self.ruta_modelo)
        if ruta.suffix != ".onnx":
            ruta_onnx = ruta.with_suffix(".onnx")
            if ruta_onnx.exists() or not ruta.exists():
                return ruta_onnx
        return ruta

    def _descargar_modelo_remoto(self, destino: Path) -> bool:
        """Descarga los pesos del modelo desde Hugging Face si no existen localmente."""
        if destino.exists():
            return True

        url_remota = getattr(settings, "URL_MODELO_HUGGINGFACE", "")
        if not url_remota:
            return False

        try:
            destino.parent.mkdir(parents=True, exist_ok=True)
            import urllib.request

            urllib.request.urlretrieve(url_remota, str(destino))
            return destino.exists()
        except Exception:
            return False

    def cargar_modelo(self) -> None:
        """Carga perezosa de la sesión ONNX optimizada para bajo consumo de RAM."""
        if self._sesion is not None:
            return

        try:
            ruta = self._resolver_ruta_onnx()
            if not ruta.exists():
                self._descargar_modelo_remoto(ruta)

            if not ruta.exists():
                return

            opciones = ort.SessionOptions()
            opciones.intra_op_num_threads = 2
            opciones.inter_op_num_threads = 1
            opciones.graph_optimization_level = ort.GraphOptimizationLevel.ORT_ENABLE_ALL

            self._sesion = ort.InferenceSession(
                str(ruta),
                sess_options=opciones,
                providers=["CPUExecutionProvider"],
            )
            self._input_name = self._sesion.get_inputs()[0].name

            metadata = self._sesion.get_modelmeta().custom_metadata_map
            if "names" in metadata:
                nombres = ast.literal_eval(metadata["names"])
                if isinstance(nombres, dict):
                    self._nombres_clases = {int(k): str(v) for k, v in nombres.items()}
        except Exception:
            self._sesion = None

    @staticmethod
    def _preprocesar_imagen(imagen: Image.Image) -> Tuple[np.ndarray, float, int, int]:
        """Aplica letterbox 640x640 y normaliza la imagen a tensor NCHW float32."""
        orig_w, orig_h = imagen.size
        escala = min(INPUT_SIZE / orig_w, INPUT_SIZE / orig_h)
        nuevo_w = int(round(orig_w * escala))
        nuevo_h = int(round(orig_h * escala))

        pad_x = (INPUT_SIZE - nuevo_w) // 2
        pad_y = (INPUT_SIZE - nuevo_h) // 2

        redimensionada = imagen.resize((nuevo_w, nuevo_h), Image.Resampling.BILINEAR)
        lienzo = Image.new("RGB", (INPUT_SIZE, INPUT_SIZE), (114, 114, 114))
        lienzo.paste(redimensionada, (pad_x, pad_y))

        arr = np.asarray(lienzo, dtype=np.float32) / 255.0
        tensor = np.ascontiguousarray(np.transpose(arr, (2, 0, 1))[np.newaxis, ...])
        return tensor, escala, pad_x, pad_y

    def detectar_en_imagen(self, imagen_bytes: bytes) -> DiagnosticoRespuestaDto:
        """Ejecuta la inferencia ONNX sobre una imagen y retorna el diagnóstico completo."""
        inicio = time.time()
        self.cargar_modelo()

        detecciones: List[DeteccionPlagaDto] = []
        clases_originales: List[str] = []

        try:
            imagen_raw = Image.open(io.BytesIO(imagen_bytes))
            imagen = ImageOps.exif_transpose(imagen_raw).convert("RGB")
            orig_w, orig_h = imagen.size

            # Guardar último escaneo recibido para depuración
            try:
                imagen.save("ml/last_scan.jpg", quality=90)
            except Exception:
                pass

            if self._sesion is not None:
                tensor, escala, pad_x, pad_y = self._preprocesar_imagen(imagen)
                salidas = self._sesion.run(None, {self._input_name: tensor})
                predicciones = salidas[0][0]  # (300, 6): [x1, y1, x2, y2, conf, cls_id]

                for fila in predicciones:
                    conf = float(fila[4])
                    if conf < settings.UMBRAL_CONFIANZA:
                        continue

                    clase_id = int(fila[5])
                    nombre_original = self._nombres_clases.get(clase_id, "anomalia_foliar")
                    clases_originales.append(nombre_original)
                    nombre_traducido = traducir_clase_a_espanol(nombre_original)

                    x1 = max(0.0, min(1.0, (float(fila[0]) - pad_x) / (orig_w * escala)))
                    y1 = max(0.0, min(1.0, (float(fila[1]) - pad_y) / (orig_h * escala)))
                    x2 = max(0.0, min(1.0, (float(fila[2]) - pad_x) / (orig_w * escala)))
                    y2 = max(0.0, min(1.0, (float(fila[3]) - pad_y) / (orig_h * escala)))

                    detecciones.append(
                        DeteccionPlagaDto(
                            clase=nombre_traducido,
                            confianza=round(conf, 3),
                            caja=BoundingBoxDto(
                                x_min=round(x1, 4),
                                y_min=round(y1, 4),
                                x_max=round(x2, 4),
                                y_max=round(y2, 4),
                            ),
                        )
                    )
        except Exception:
            pass

        (
            estado_general,
            salud_porcentaje,
            recomendaciones,
            fichas_tecnicas,
        ) = generar_recomendaciones_agronomicas(clases_originales)

        tiempo_ms = round((time.time() - inicio) * 1000, 2)

        herramientas_unicas: List[str] = []
        for ficha in fichas_tecnicas:
            for h in ficha.herramientas_sugeridas:
                if h not in herramientas_unicas:
                    herramientas_unicas.append(h)

        return DiagnosticoRespuestaDto(
            estado_general=estado_general,
            salud_porcentaje=round(salud_porcentaje, 1),
            total_plagas_detectadas=len(detecciones),
            detecciones=detecciones,
            recomendaciones=recomendaciones,
            herramientas=herramientas_unicas,
            fichas_tecnicas=fichas_tecnicas,
            tiempo_procesamiento_ms=tiempo_ms,
        )


detector_plagas = DetectorPlagas()
