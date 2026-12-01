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
from protocolo.mensajesSistema import recvMensajeSistema, FinMensajeSistema, CantidadPalabrasLoteMensajeSistema, FinPromMensajeSistema, ClienteMuertoMensajeSistema


MOMHOST = os.environ["MOMHOST"]
COLAPROMEDIO = os.environ["COLAPROMEDIO"]
COLACUENTAPROM = os.environ["COLACUENTAPROM"]
TOTALCUENTAPROM = int(os.environ["TOTALCUENTAPROM"])
TOTALTRANSFORMADORES = int(os.environ["TOTALTRANSFORMADORES"])

ID = os.environ["ID"]

SUMA = 0
CUENTA = 1


class Promedio:
    def __init__(self):
        self.colaPromedio = MessageMiddlewareQueue(MOMHOST, COLAPROMEDIO + "_" + ID)
        self.colaCuentaProm = [MessageMiddlewareQueue(MOMHOST, COLACUENTAPROM + "_" + str(i)) for i in range(TOTALCUENTAPROM)]

        self.clientes: dict[uuid.UUID, list[int]] = {}

        self.wal = Wal()
        self.contador = contadorEof(TOTALTRANSFORMADORES)


    def _estado(self, clienteId: str) -> list:
        if clienteId not in self.clientes:
            self.clientes[clienteId] = [0, 0]
        return self.clientes[clienteId]


    def _procesarData(self, mensajes: CantidadPalabrasLoteMensajeSistema) -> None:
        estado = self._estado(str(mensajes.clienteId))

        for mensaje in mensajes.mensajes:
            estado[SUMA] += mensaje.cantidad
            estado[CUENTA] += 1


    def _procesarEOF(self, mensaje: FinMensajeSistema) -> None:
        clienteId = str(mensaje.clienteId)
        if self.contador.eofRecibido(mensaje.clienteId, mensaje.origen):
            estado = self._estado(clienteId)
            promedio = estado[SUMA] // estado[CUENTA] if estado[CUENTA] > 0 else 0
            logging.debug(f"Total: {estado[SUMA]}")
            logging.debug(f"Cuenta: {estado[CUENTA]}")
            logging.debug(f"Promedio : {promedio}")

            # Todos los cuentaProm necesitan el promedio para filtrar sus articulos
            for cola in self.colaCuentaProm:
                cola.send(FinPromMensajeSistema(mensaje.clienteId, promedio, mensaje.totalMsg).aBytes())

            self.contador.finalizar(mensaje.clienteId)
            del self.clientes[clienteId]
        

    def _abortarCliente(self, clienteId, bytes: bytes) -> None:
        self.clientes.pop(str(clienteId), None)
        for cola in self.colaCuentaProm:
            cola.send(bytes)
        self.contador.finalizar(clienteId)


    def _procesarMensaje(self, bytes):
        mensaje = recvMensajeSistema(bytes)
        if self.contador.yaFinalizado(mensaje.clienteId):
            logging.debug(f"Descarto mensaje de {mensaje.clienteId}: cliente ya finalizado")
        elif isinstance(mensaje, FinMensajeSistema):
            self._procesarEOF(mensaje)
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
                self.wal.guardarEstado(self.clientes, self.contador.state())            
            ack()
        except Exception as e:
            logging.error(e)
            logging.error(traceback.format_exc())
            nack()


    def _recuperarse(self):
        try:
            self.clientes, contador = self.wal.recuperarEstadoPromedio()
            self.contador.load_state(contador)

            for logBytes in self.wal.recuperarMensajes():
                self._procesarMensaje(logBytes)
            
        except Exception as e:
            logging.error(e)
            logging.error(traceback.format_exc())


    def iniciar(self):
        latido = Latido(self.colaPromedio.connection)
        thread_latido = threading.Thread(target=latido.start, daemon=True)
        thread_latido.start()
        
        self._recuperarse()

        self.colaPromedio.start_consuming(self.procesarMensaje)
        self._close_connections()

        thread_latido.join()


    def manejarSigterm(self) -> None:
        self.colaPromedio.remote_stop()


    def _close_connections(self):
        self.colaPromedio.close()
        for cola in self.colaCuentaProm:
            cola.close()


def main() -> int:
    logging.basicConfig(level=logging.INFO)
    promedio = Promedio()
    signal.signal(signal.SIGTERM, lambda signum, frame: promedio.manejarSigterm())
    promedio.iniciar()
    return 0


if __name__ == "__main__":
    main()
