from ia_engine.ia_params_dto import IaParamsDto
from ia_engine.ia_text_processor import IaTextProcessor
from ia_engine.gemini_ia_text_adapter import GeminiIaTextAdapter


class IaTextProcessorUseCase:
    def __init__(self, ia_text_processor: IaTextProcessor):
        self._ia_text_processor = ia_text_processor

    def process_text(self, text: str, rules: list[str]) -> str:
        return self._ia_text_processor.process_text(text=text, rules=rules)


class IaTextProcessorUseCaseWiring:
    def __init__(self, ia_params: IaParamsDto):
        self._ia_params = ia_params

    def get_ia_text_processor_use_case(self) -> IaTextProcessorUseCase:
        adapter = GeminiIaTextAdapter(ia_params=self._ia_params)
        processor = IaTextProcessor(ia_text_port=adapter)
        return IaTextProcessorUseCase(ia_text_processor=processor)
