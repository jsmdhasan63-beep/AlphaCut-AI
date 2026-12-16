from .config import get_settings

class VideoRejected(ValueError): pass

def validate_video(filename: str, size: int):
    allowed={".mp4", ".mov", ".webm"}
    suffix="."+filename.rsplit(".",1)[-1].lower() if "." in filename else ""
    if suffix not in allowed: raise VideoRejected("Use an MP4, MOV, or WEBM video.")
    if size >= get_settings().max_video_bytes: raise VideoRejected("Video must be smaller than 50 MB.")
    if size <= 0: raise VideoRejected("The uploaded video is empty.")
    return True
