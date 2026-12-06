# Third-Party Notices & Licenses

DirectKinect uses the following open-source libraries and AI models (downloaded on demand at runtime; not redistributed in this repository):

| Component | License | Source |
|---|---|---|
| **MediaPipe** (`PoseLandmarker` & Lite/Full `.task` models) | Apache-2.0 | https://github.com/google-ai-edge/mediapipe |
| **BlazePose Heavy ONNX** (`unity/inference-engine-blaze-pose`) | Apache-2.0 | https://huggingface.co/unity/inference-engine-blaze-pose |
| **ONNX Runtime (DirectML)** | MIT | https://github.com/microsoft/onnxruntime |
| **OpenCV (`opencv-python`)** | Apache-2.0 | https://github.com/opencv/opencv |
| **CustomTkinter** | MIT | https://github.com/TomSchimansky/CustomTkinter |
| **FastAPI** | MIT | https://github.com/fastapi/fastapi |
| **Uvicorn** | BSD-3-Clause | https://github.com/encode/uvicorn |
| **cryptography** | Apache-2.0 / BSD-3-Clause | https://github.com/pyca/cryptography |
| **qrcode** | BSD-3-Clause | https://github.com/lincolnloop/python-qrcode |
| **Pillow** | MIT-CMU | https://github.com/python-pillow/Pillow |
| **NumPy** | BSD-3-Clause | https://github.com/numpy/numpy |

## Clean-Room Virtual `Kinect10.dll` Bridge

`bridge/Kinect10.cpp` is an independent, clean-room C++ implementation written from scratch for interoperability with Windows x64 applications that consume the standard Kinect for Windows SDK v1.x ABI (`INuiSensor` / `INuiFrameTexture`). It does not contain any Microsoft SDK source code, proprietary libraries, or game assets.
