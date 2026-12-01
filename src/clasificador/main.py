import os
import signal
import logging
import threading
import traceback
from wal import Wal
from latido import Latido
from contadorEof import contadorEof
from middleware import MessageMiddlewareQueue
from protocolo.mensajesCliente import LENGUAJEINGLES
from protocolo.mensajesSistema import recvMensajeSistema, FinMensajeSistema, ClienteMuertoMensajeSistema, LoteDataMensajeSistema, ImgMensajeSistema, ImgLoteMensajeSistema, Respuesta1MensajeSistema, TransformadorMensajeSistema, TransformadorLoteMensajeSistema, ETAPA_CLASIFICADOR, origenGateway


MOMHOST = os.environ["MOMHOST"]
COLADATOS = os.environ["COLADATOS"]
COLARESPUESTAS = os.environ["COLARESPUESTAS"]
COLAIMGDESCARGA = os.environ["COLAIMGDESCARGA"]
COLATRANSFORMADOR = os.environ["COLATRANSFORMADOR"]
TOTALTRANSFORMADORES = int(os.environ["TOTALTRANSFORMADORES"])
TOTALIMGDESCARGADORES = int(os.environ["TOTALIMGDESCARGADORES"])

ID = int(os.environ["ID"])

class Clasificador:
    def __init__(self):
        self.colaRespuestas = MessageMiddlewareQueue(MOMHOST, COLARESPUESTAS)
        self.colaDatos = MessageMiddlewareQueue(MOMHOST, COLADATOS + "_" + str(ID))
        self.colaImgDescarga = [MessageMiddlewareQueue(MOMHOST, COLAIMGDESCARGA + "_" + str(i)) for i in range(TOTALIMGDESCARGADORES)]
        self.colaTransformador = [MessageMiddlewareQueue(MOMHOST, COLATRANSFORMADOR + "_" + str(i)) for i in range(TOTALTRANSFORMADORES)]

        self.wal = Wal()
        self.contador = contadorEof(1) # El unico nodo anterior es el gateway


    def _procesarData(self, loteMensaje: LoteDataMensajeSistema) -> None:
        logging.debug(f"Recibo lote {loteMensaje.secuencia} de {loteMensaje.clienteId}")
        imgMensajes = []
        transformadorMensajes = []
        for indice, mensaje in enumerate(loteMensaje.lote):
            if mensaje.lenguaje == LENGUAJEINGLES and mensaje.fecha <= 2020:
                idRespuesta = (ETAPA_CLASIFICADOR, ID, loteMensaje.secuencia, indice)
                self.colaRespuestas.send(Respuesta1MensajeSistema(loteMensaje.clienteId, mensaje.url, mensaje.fecha, idRespuesta).aBytes())
            if mensaje.fecha <= 2020 and mensaje.biografia == 1:
                imgMensajes.append(ImgMensajeSistema(loteMensaje.clienteId, mensaje.url, mensaje.nombre, mensaje.imgUrl))

            transformadorMensajes.append(TransformadorMensajeSistema(mensaje.url, mensaje.fecha, mensaje.resumen, mensaje.lenguaje))

        particion = loteMensaje.clienteId.int + loteMensaje.secuencia
        self.colaImgDescarga[particion % TOTALIMGDESCARGADORES].send(ImgLoteMensajeSistema(loteMensaje.clienteId, imgMensajes, loteMensaje.secuencia).aBytes())
        self.colaTransformador[particion % TOTALTRANSFORMADORES].send(TransformadorLoteMensajeSistema(loteMensaje.clienteId, transformadorMensajes, loteMensaje.secuencia).aBytes())


    def _finalizarCliente(self, fin: FinMensajeSistema) -> None:
        clienteId = fin.clienteId
        self.colaRespuestas.send(FinMensajeSistema(clienteId, origen=origenGateway(ETAPA_CLASIFICADOR, ID)).aBytes())

        logging.debug(f"Mando EOF de {clienteId} con total {fin.totalMsg}")
        for cola in self.colaImgDescarga + self.colaTransformador:
            cola.send(FinMensajeSistema(clienteId, fin.totalMsg, ID).aBytes())
        self.contador.finalizar(clienteId)


    def _abortarCliente(self, clienteId, bytes: bytes) -> None:
        for cola in self.colaImgDescarga + self.colaTransformador:
            cola.send(bytes)
        self.contador.finalizar(clienteId)


    def _procesarMensaje(self, bytes: bytes):
        mensaje = recvMensajeSistema(bytes)
        if self.contador.yaFinalizado(mensaje.clienteId):
            logging.debug(f"Descarto mensaje de {mensaje.clienteId}: cliente ya finalizado")
        elif isinstance(mensaje, FinMensajeSistema):
            if self.contador.eofRecibido(mensaje.clienteId, mensaje.origen):
                self._finalizarCliente(mensaje)
        elif isinstance(mensaje, ClienteMuertoMensajeSistema):
            self._abortarCliente(mensaje.clienteId, bytes)
        elif self.contador.yaProcesado(mensaje.clienteId, mensaje.secuencia):
            logging.debug(f"Descarto lote {mensaje.secuencia} de {mensaje.clienteId}: duplicado")
        else:
            self._procesarData(mensaje)
            self.contador.procesado(mensaje.clienteId, mensaje.secuencia)


    def procesarMensaje(self, bytes, ack, nack):
        try:
            
            self.wal.guardarMensaje(bytes)

            self._procesarMensaje(bytes)
            
            if self.wal.tiempoDeCheckpoint():
                self.wal.guardarEstado({}, self.contador.state())
            ack()

        except Exception as e:
            logging.error(e)
            logging.error(traceback.format_exc())
            nack()


    def _recuperarse(self):
        try:
            _, contador = self.wal.recuperarEstado()
            self.contador.load_state(contador)

            for logBytes in self.wal.recuperarMensajes():
                self._procesarMensaje(logBytes)

        except Exception as e:
            logging.error(e)
            logging.error(traceback.format_exc())


    def iniciar(self):
        latido = Latido(self.colaDatos.connection)
        thread_latido = threading.Thread(target=latido.start, daemon=True)
        thread_latido.start()

        self._recuperarse()

        self.colaDatos.start_consuming(self.procesarMensaje)
        self._close_connections()
        thread_latido.join()


    def manejarSigterm(self) -> None:
        self.colaDatos.remote_stop() #mando la señal para que el hilo que maneja corte el channel esto vuelve a lo
                                     #que va despues de invocar al hilo en iniciar

    def _close_connections(self):
        self.colaDatos.close()
        self.colaRespuestas.close()
        for cola in self.colaImgDescarga + self.colaTransformador:
            cola.close()


def main() -> int:
    logging.basicConfig(level=logging.INFO)
    clasificador = Clasificador()
    signal.signal(signal.SIGTERM, lambda signum, frame: clasificador.manejarSigterm())
    clasificador.iniciar()
    return 0


if __name__ == "__main__":
    main()
