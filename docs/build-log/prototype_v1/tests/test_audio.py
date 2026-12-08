from app.audio import Codec
def test_audio():
    c=Codec(); assert len(c.inbound(bytes([255])*160))>= 630
    assert len(c.outbound(bytes(960)))>=150
