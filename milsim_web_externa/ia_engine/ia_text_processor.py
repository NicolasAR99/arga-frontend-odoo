from abc import ABC, abstractmethod


class IaTextPort(ABC):
    @abstractmethod
    def process_text(self, prompt: str) -> str:
        pass


class IaTextProcessor:
    def __init__(self, ia_text_port: IaTextPort):
        self._ia_text_port = ia_text_port

    def process_text(self, text: str, rules: list[str]) -> str:
        if not text:
            return ""
        if not rules:
            return text
        prompt = self._build_prompt(text=text, rules=rules)
        return self._ia_text_port.process_text(prompt=prompt)

    def _build_prompt(self, text: str, rules: list[str]) -> str:
        rules_text = "\n".join(f"- {r}" for r in rules)
        return (
            "Para el siguiente briefing de misión militar, aplicá estrictamente estas reglas:\n"
            f"{rules_text}\n\n"
            "Devolvé únicamente el resumen final procesado, sin títulos ni aclaraciones:\n"
            f"{text}\n"
        )
