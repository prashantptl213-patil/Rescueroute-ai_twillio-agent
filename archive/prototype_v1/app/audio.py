# Python 3.11/3.12: stateful conversion, no WAV headers.
import audioop
class Codec:
    def __init__(self):
        self.in_state = self.out_state = None
    def inbound(self, data):
        pcm = audioop.ulaw2lin(data, 2)
        pcm, self.in_state = audioop.ratecv(pcm, 2, 1, 8000, 16000, self.in_state)
        return pcm
    def outbound(self, data):
        pcm, self.out_state = audioop.ratecv(data, 2, 1, 24000, 8000, self.out_state)
        return audioop.lin2ulaw(pcm, 2)
