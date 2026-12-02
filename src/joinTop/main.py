import os
import uuid
import signal
import logging
import traceback
import threading
from wal import Wal
from latido import Latido
from contadorEof import contadorEof
from middleware import MessageMiddlewareQueue
from protocolo.mensajesSistema import recvMensajeSistema, FinMensajeSistema, PalabrasLoteMensajeSistema, Respuesta4MensajeSistema, ETAPA_JOIN, origenGateway, ClienteMuertoMensajeSistema


MOMHOST = os.environ["MOMHOST"]
COLATOPGLOBAL = os.environ["COLATOPGLOBAL"]
COLARESPUESTAS = os.environ["COLARESPUESTAS"]
TOTALTOPPARCIAL = int(os.environ["TOTALTOPPARCIAL"])

ID = os.environ["ID"]


class JoinTop:
    def __init__(self):
        self.colaRespuestas = MessageMiddlewareQueue(MOMHOST, COLARESPUESTAS)
        self.colaTopGlobal = MessageMiddlewareQueue(MOMHOST, COLATOPGLOBAL + "_" + ID)

        self.clientes: dict[uuid.UUID, dict[str, int]] = {}
        self.contador = contadorEof(TOTALTOPPARCIAL)
        self.wal = Wal()


    def _procesarData(self, mensajes: PalabrasLoteMensajeSistema) -> None:
        clienteId = mensajes.clienteId
        if clienteId not in self.clientes:
            self.clientes[clienteId] = {}

        for mensaje in mensajes.mensajes:
            logging.debug(f"[join] Recibi {clienteId} top parcial {mensaje.palabras}")
            self.clientes[clienteId] = self.clientes[clienteId] | mensaje.palabras

    def _top20(self, palabras: dict[str, int]) -> dict[str, int]:
        top = sorted(palabras.items(), key=lambda item: item[1], reverse=True)
        return dict(top[:20])

    def _procesarEOF(self, mensaje: FinMensajeSistema) -> None:
        logging.debug(f"[join] Recibi {mensaje.clienteId} EOF de {mensaje.origen}")
        if self.contador.eofRecibido(mensaje.clienteId, mensaje.origen):
            palabras = self.clientes.pop(mensaje.clienteId, {})
            idRespuesta = (ETAPA_JOIN, int(ID), 0, 0)
            self.colaRespuestas.send(Respuesta4MensajeSistema(mensaje.clienteId, self._top20(palabras), idRespuesta).aBytes())
            self.colaRespuestas.send(FinMensajeSistema(mensaje.clienteId, origen=origenGateway(ETAPA_JOIN, int(ID))).aBytes())
            self.contador.finalizar(mensaje.clienteId)


    def _abortarCliente(self, clienteId) -> None:
        self.clientes.pop(clienteId, None)
        self.contador.finalizar(clienteId)


    def _procesarMensaje(self, bytes: bytes):
        mensaje = recvMensajeSistema(bytes)
        if self.contador.yaFinalizado(mensaje.clienteId):
            logging.debug(f"Descarto mensaje de {mensaje.clienteId}: cliente ya finalizado")
        elif isinstance(mensaje, FinMensajeSistema):
            self._procesarEOF(mensaje)
        elif isinstance(mensaje, ClienteMuertoMensajeSistema):
            self._abortarCliente(mensaje.clienteId)
        elif self.contador.yaProcesado(mensaje.clienteId, mensaje.secuencia):
            logging.debug(f"Descarto parcial {mensaje.secuencia} de {mensaje.clienteId}: duplicado")
        else:
            self._procesarData(mensaje)
            self.contador.procesado(mensaje.clienteId, mensaje.secuencia)


    def procesarMensaje(self, bytes, ack, nack):
        try:
            
            self.wal.guardarMensaje(bytes)

            self._procesarMensaje(bytes)

            if self.wal.tiempoDeCheckpoint():
                self.wal.guardarEstado(self.clientes, self.contador.state())
            ack()

        except Exception as e:
            logging.error(e)
            logging.error(traceback.format_exc())
            nack()


    def _recuperarse(self):
        try:
            self.clientes, contador = self.wal.recuperarEstadoJoin()
            self.contador.load_state(contador)

            for logBytes in self.wal.recuperarMensajes():
                self._procesarMensaje(logBytes)

        except Exception as e:
            logging.error(e)
            logging.error(traceback.format_exc())


    def iniciar(self):
        latido = Latido(self.colaTopGlobal.connection)
        thread_latido = threading.Thread(target=latido.start, daemon=True)
        thread_latido.start()

        self._recuperarse()

        self.colaTopGlobal.start_consuming(self.procesarMensaje)
        self._close_connections()


    def manejarSigterm(self) -> None:
        self.colaTopGlobal.remote_stop()


    def _close_connections(self):
        self.colaRespuestas.close()
        self.colaTopGlobal.close()


def main() -> int:
    logging.basicConfig(level=logging.INFO)
    joinTop = JoinTop()
    signal.signal(signal.SIGTERM, lambda signum, frame: joinTop.manejarSigterm())
    joinTop.iniciar()
    return 0


if __name__ == "__main__":
    main()
