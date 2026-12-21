"""
Presence & Permission Helper for Laptop Auto-Reply
Quickly opens the laptop webcam for ~1 second, checks whether Krushna's face
is present in front of the laptop, and immediately releases the camera.
"""

import time
from typing import Dict

from app.core.logger import logger


def check_user_in_front_of_laptop_sync() -> Dict[str, object]:
    """
    Open default webcam briefly, capture up to 4 frames, detect frontal face,
    and immediately release the camera.
    Returns: {"present": bool, "camera_available": bool, "reason": str}
    """
    try:
        import cv2
    except ImportError:
        logger.warning("[Presence] opencv-python-headless not installed; assuming user away.")
        return {"present": False, "camera_available": False, "reason": "cv2_missing"}

    cap = None
    try:
        cap = cv2.VideoCapture(0, cv2.CAP_DSHOW)
        if not cap or not cap.isOpened():
            if cap:
                cap.release()
            cap = cv2.VideoCapture(0)
        if not cap or not cap.isOpened():
            return {"present": False, "camera_available": False, "reason": "no_camera"}

        cascade_path = cv2.data.haarcascades + "haarcascade_frontalface_default.xml"
        face_cascade = cv2.CascadeClassifier(cascade_path)

        # Warm up camera sensor briefly and check up to 4 frames
        detected = False
        for i in range(4):
            ok, frame = cap.read()
            if not ok or frame is None:
                time.sleep(0.15)
                continue
            if i == 0:
                time.sleep(0.15)
                continue
            gray = cv2.cvtColor(frame, cv2.COLOR_BGR2GRAY)
            faces = face_cascade.detectMultiScale(
                gray,
                scaleFactor=1.15,
                minNeighbors=4,
                minSize=(50, 50),
            )
            if len(faces) > 0:
                detected = True
                break
            time.sleep(0.1)

        logger.info(f"[Presence] Camera check complete: user_present={detected}")
        return {
            "present": detected,
            "camera_available": True,
            "reason": "face_detected" if detected else "no_face",
        }
    except Exception as e:
        logger.warning(f"[Presence] Camera check failed: {e}")
        return {"present": False, "camera_available": False, "reason": str(e)}
    finally:
        if cap is not None:
            try:
                cap.release()
            except Exception:
                pass
