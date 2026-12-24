import json
import re
import urllib.request
from ia_engine.ia_params_dto import IaParamsDto
from ia_engine.ia_text_processor import IaTextPort

try:
    import google.generativeai as genai
    GENAI_SDK_AVAILABLE = True
except Exception:
    GENAI_SDK_AVAILABLE = False


class GeminiIaTextAdapter(IaTextPort):
    """Adaptador Gemini basado en gemini_ia_api-main con respaldo REST automático."""

    FALLBACK_MODELS = ("gemini-2.5-flash", "gemini-2.0-flash", "gemini-1.5-flash")

    def __init__(self, ia_params: IaParamsDto):
        self._ia_params = ia_params

    def _candidate_models(self):
        seen = []
        for m in (self._ia_params.model,) + self.FALLBACK_MODELS:
            if m and m not in seen:
                seen.append(m)
        return seen

    def _call_sdk(self, model_name: str, prompt: str) -> str:
        genai.configure(api_key=self._ia_params.api_key)
        model = genai.GenerativeModel(model_name)
        response = model.generate_content(prompt)
        text = getattr(response, "text", "") or ""
        return re.sub(r"\s+", " ", text).strip()

    def _call_rest(self, model_name: str, prompt: str) -> str:
        url = (
            f"https://generativelanguage.googleapis.com/v1beta/models/"
            f"{model_name}:generateContent?key={self._ia_params.api_key}"
        )
        body = {
            "contents": [{"parts": [{"text": prompt}]}],
            "generationConfig": {"temperature": 0.35, "maxOutputTokens": 260},
        }
        req = urllib.request.Request(
            url,
            data=json.dumps(body).encode("utf-8"),
            headers={"Content-Type": "application/json"},
            method="POST",
        )
        with urllib.request.urlopen(req, timeout=20) as resp:
            data = json.loads(resp.read().decode("utf-8"))
        parts = data.get("candidates", [{}])[0].get("content", {}).get("parts", [])
        text = " ".join(p.get("text", "") for p in parts).strip()
        return re.sub(r"\s+", " ", text).strip()

    def process_text(self, prompt: str) -> str:
        if not self._ia_params.api_key:
            return ""
        for model_name in self._candidate_models():
            if GENAI_SDK_AVAILABLE:
                try:
                    res = self._call_sdk(model_name, prompt)
                    if res:
                        return res
                except Exception:
                    pass
            try:
                res = self._call_rest(model_name, prompt)
                if res:
                    return res
            except Exception:
                continue
        return ""
