"""drives the converter's job system: once per frame, ConverterExt.onFrame hands worker results to their callbacks
and starts due scans"""


def onFrameStart(frame: int) -> None:
    converter = parent.Converter
    if converter.extensionsReady:
        converter.ext.Converter.onFrame()
