import os
import uuid
import signal
import logging
import threading
import traceback
from latido import Latido
from contadorEof import contadorEof
from middleware import MessageMiddlewareQueue
from wal import Wal, MENSAJES_PARA_CHECKPOINT
from protocolo.mensajesSistema import recvMensajeSistema, FinPromMensajeSistema,ClienteMuertoMensajeSistema, CantidadPalabrasLoteMensajeSistema, Respuesta5MensajeSistema, FinMensajeSistema, ETAPA_CUENTAPROM, origenGateway


MOMHOST = os.environ["MOMHOST"]
COLARESPUESTAS = os.environ["COLARESPUESTAS"]
COLACUENTAPROM = os.environ["COLACUENTAPROM"]
TOTALTRANSFORMADORES = int(os.environ["TOTALTRANSFORMADORES"])

ID = os.environ["ID"]
LOTE = int(os.environ.get("LOTE",100))

POS_EOF=1
POS_PROMEDIO=0

class CuentaProm:
    def __init__(self):
        self.colaRespuestas = MessageMiddlewareQueue(MOMHOST, COLARESPUESTAS)
        self.colaCuentaProm = MessageMiddlewareQueue(MOMHOST, COLACUENTAPROM + "_" + ID)

        self.contador = contadorEof(TOTALTRANSFORMADORES)

        self.clientes: dict[uuid.UUID, list[int | bool]] = {}
        self.wal = Wal()


    def _procesarData(self, mensajes: CantidadPalabrasLoteMensajeSistema) -> None:
        with open(str(mensajes.clienteId), "a", encoding="utf-8") as f:
            for mensaje in mensajes.mensajes:
                f.write(f"{mensaje.url};;;;;{mensaje.cantidad}\n")


    def _finalizarCliente(self, clienteId, promedio: int) -> None:
        archivo = str(clienteId)
        if os.path.exists(archivo):
            with open(archivo, "r", encoding="utf-8") as f:
                urls = [0] * (MENSAJES_PARA_CHECKPOINT * LOTE)
                data = {}
                tanda = 0
                i = 0
                for linea in f.readlines():
                    url, cantidad = linea.strip().split(";;;;;", 1)
                    if int(cantidad) > promedio and url not in urls:
                        data[url] = int(cantidad)

                        urls[i % (MENSAJES_PARA_CHECKPOINT * LOTE)] = url 
                        i += 1

                        if len(data) == LOTE:
                            idRespuesta = (ETAPA_CUENTAPROM, int(ID), 0, tanda)
                            self.colaRespuestas.send(Respuesta5MensajeSistema(clienteId, data, idRespuesta).aBytes())
                            data = {}
                            tanda += 1

                if len(data) > 0:
                    idRespuesta = (ETAPA_CUENTAPROM, int(ID), 0, tanda)
                    self.colaRespuestas.send(Respuesta5MensajeSistema(clienteId, data, idRespuesta).aBytes())
            os.remove(archivo)

        self.colaRespuestas.send(FinMensajeSistema(clienteId, origen=origenGateway(ETAPA_CUENTAPROM, int(ID))).aBytes())
        logging.debug(f"Mando EOF de {clienteId}")


    def _aFinalizadoElCliente(self, clienteId):
        estado_cliente = self.clientes.get(clienteId, [None, False])
        return estado_cliente[POS_PROMEDIO] is not None and estado_cliente[POS_EOF]


    def _intentarFinalizar(self, clienteId) -> None:
        if self._aFinalizadoElCliente(clienteId):
            estado_cliente = self.clientes.pop(clienteId)
            self._finalizarCliente(clienteId, estado_cliente[POS_PROMEDIO])
            self.contador.finalizar(clienteId)


    def _agregarEof(self, clienteId):
        estado_cliente = self.clientes.get(clienteId, [None, False])
        estado_cliente[POS_EOF] = True
        self.clientes[clienteId] = estado_cliente


    def _agregarPromedio(self, clienteId, promedio): 
        estado_cliente = self.clientes.get(clienteId, [None, False])
        estado_cliente[POS_PROMEDIO] = promedio
        self.clientes[clienteId] = estado_cliente


    def _abortarCliente(self, clienteId) -> None:
        self.clientes.pop(clienteId, None)
        archivo = str(clienteId)
        if os.path.exists(archivo):
            os.remove(archivo)
        self.contador.finalizar(clienteId)


    def _procesarMensaje(self, bytes: bytes):
        mensaje = recvMensajeSistema(bytes)
        if self.contador.yaFinalizado(mensaje.clienteId):
            logging.debug(f"Descarto mensaje de {mensaje.clienteId}: cliente ya finalizado")
        elif isinstance(mensaje, FinPromMensajeSistema):
            self._agregarPromedio(mensaje.clienteId, mensaje.promedio)
            self._intentarFinalizar(mensaje.clienteId)
        elif isinstance(mensaje, FinMensajeSistema):
            if self.contador.eofRecibido(mensaje.clienteId, mensaje.origen):
                self._agregarEof(mensaje.clienteId)
                self._intentarFinalizar(mensaje.clienteId)
        elif isinstance(mensaje, ClienteMuertoMensajeSistema):
            self._abortarCliente(mensaje.clienteId)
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
            estado, contador = self.wal.recuperarEstadoPromedio()
            self.clientes = {uuid.UUID(clienteId): estadoCliente for clienteId, estadoCliente in estado.items()}
            self.contador.load_state(contador)

            for logBytes in self.wal.recuperarMensajes():
                self._procesarMensaje(logBytes)
                
        except Exception as e:
            logging.error(e)
            logging.error(traceback.format_exc())


    def iniciar(self):
        latido = Latido(self.colaCuentaProm.connection)
        thread_latido = threading.Thread(target=latido.start, daemon=True)
        thread_latido.start()

        self._recuperarse()

        self.colaCuentaProm.start_consuming(self.procesarMensaje)
        self._close_connections()
        thread_latido.join()


    def manejarSigterm(self) -> None:
        self.colaCuentaProm.remote_stop()


    def _close_connections(self):
        self.colaCuentaProm.close()
        self.colaRespuestas.close()


def main() -> int:
    logging.basicConfig(level=logging.INFO)
    cuentaProm = CuentaProm()
    signal.signal(signal.SIGTERM, lambda signum, frame: cuentaProm.manejarSigterm())
    cuentaProm.iniciar()
    return 0


if __name__ == "__main__":
    main()
