import os
import socket
from safeSocket import safeSend, safeRecv

LATIDOPORT = int(os.environ["LATIDOPORT"])

LATIDO_MENSAJE = b'\x01'

class Latido():
    def __init__(self, pikaConnection = None) -> None:
        self.pikaConnection = pikaConnection
        self.socket = socket.socket(socket.AF_INET, socket.SOCK_STREAM)


    def start(self) -> None:
        self.socket.bind(("0.0.0.0", LATIDOPORT))
        self.socket.listen()
        while True:
            maestroSocket, _ = self.socket.accept()
            while True:
                try:
                    _ = safeRecv(maestroSocket, 1)
                    safeSend(maestroSocket, LATIDO_MENSAJE)
                    pass
                    if self.pikaConnection != None:
                        self.pikaConnection.add_callback_threadsafe(lambda: latir(maestroSocket))
                    else:
                        latir(maestroSocket)
                except Exception:
                    maestroSocket.close()
                    break
                

def latir(maestroSocket: socket.socket):
    try:
        safeSend(maestroSocket, LATIDO_MENSAJE)
    except Exception:
        maestroSocket.close()

# TODO: donde sea q esta instanciado hay que corroborar y borrar los recursos al hacer sigtemr