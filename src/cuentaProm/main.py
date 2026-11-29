import os
import signal
import logging
import threading
import traceback
from latido import Latido
from wal import Wal
from contadorEof import contadorEof
from middleware import MessageMiddlewareQueue
from protocolo.mensajesSistema import recvMensajeSistema, FinPromMensajeSistema,ClienteMuertoMensajeSistema, CantidadPalabrasLoteMensajeSistema, Respuesta5MensajeSistema, FinMensajeSistema, ETAPA_CUENTAPROM, origenGateway


MOMHOST = os.environ["MOMHOST"]
COLARESPUESTAS = os.environ["COLARESPUESTAS"]
COLACUENTAPROM = os.environ["COLACUENTAPROM"]
TOTALTRANSFORMADORES = int(os.environ["TOTALTRANSFORMADORES"])
ID = os.environ["ID"]
LOTE = int(os.environ.get("LOTE",100))

POS_PROMEDIO=0
POS_EOF=1

class CuentaProm:
    def __init__(self):
        self.colaRespuestas = MessageMiddlewareQueue(MOMHOST, COLARESPUESTAS)
        self.colaCuentaProm = MessageMiddlewareQueue(MOMHOST, COLACUENTAPROM + "_" + ID)

        self.contador = contadorEof(TOTALTRANSFORMADORES)
        # Para cerrar un cliente hacen falta los EOF de todos los transformadores y el promedio
#        self.eofsCompletos = set()
#        self.promedios = {}
        self.clientes = {}
        self.wal = Wal()

    # TODO: este no tiene nada en memoria. Con esto alcanza (?
    def _procesarData(self, mensajes: CantidadPalabrasLoteMensajeSistema) -> None:
        with open(str(mensajes.clienteId), "a", encoding="utf-8") as f:
            for mensaje in mensajes.mensajes:
                f.write(f"{mensaje.url};;;;;{mensaje.cantidad}\n")


    def _intentarFinalizar(self, clienteId) -> None:
        if self._aFinalizadoElCliente(clienteId):
            estado_cliente = self.clientes.pop(clienteId)
            self._finalizarCliente(clienteId, estado_cliente[POS_PROMEDIO])
            self.contador.finalizar(clienteId)


    def _finalizarCliente(self, clienteId, promedio: int) -> None:
        archivo = str(clienteId)
        if os.path.exists(archivo):
            with open(archivo, "r", encoding="utf-8") as f:
                data = {}
                tanda = 0
                for linea in f.readlines():
                    url, cantidad = linea.strip().split(";;;;;", 1)
                    if int(cantidad) > promedio:
                        data[url] = int(cantidad)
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
        logging.info(f"Mando EOF de {clienteId}")

    def _recuperarse(self):
        try:
            self.clientes, contador = self.wal.recuperarEstadoPromedio()
#            self.promedio = estado.get("p",{})
#            self.eofsCompletos = estado.get("eof",set())
            self.contador.load_state(contador)

            for logBytes in self.wal.recuperarMensajes():
                log = recvMensajeSistema(logBytes)

                if isinstance(log, FinMensajeSistema):
                    if self.contador.eofRecibido(log.clienteId, log.origen):
                        self._finalizarCliente(log.clienteId)
                        self.contador.finalizar(log.clienteId)
                elif self.contador.yaFinalizado(log.clienteId) or self.contador.yaProcesado(log.clienteId, log.secuencia):
                    logging.debug(f"Descarto lote {log.secuencia} de {log.clienteId}")
                else:
                    self.contador.procesado(log.clienteId, log.secuencia)
                    self._procesarData(log)
        except Exception as e:
            print(f"{e}")
            print(traceback.format_exc())

    def _agregarEof(self, clienteId):
        estado_cliente = self.clientes.get(clienteId, [0,False])
        estado_cliente[POS_EOF] = True
        self.clientes[clienteId] = estado_cliente

    def _agregarPromedio(self, clienteId, promedio): 
        estado_cliente = self.clientes.get(clienteId, [0,False])
        estado_cliente[POS_PROMEDIO] = promedio
        self.clientes[clienteId] = estado_cliente

    def _aFinalizadoElCliente(self, clienteId):
        estado_cliente = self.clientes.get(clienteId, [0,False])
        return estado_cliente[POS_PROMEDIO] > 0 and estado_cliente[POS_EOF]

    def procesarMensaje(self, bytes, ack, nack):
        try:
            mensaje = recvMensajeSistema(bytes)
            self.wal.guardarMensaje(bytes)

            if self.contador.yaFinalizado(mensaje.clienteId):
                logging.info(f"Descarto mensaje de {mensaje.clienteId}: cliente ya finalizado")
            elif isinstance(mensaje, FinPromMensajeSistema):
                self._agregarPromedio(mensaje.clienteId, mensaje.promedio)
                self._intentarFinalizar(mensaje.clienteId)
            elif isinstance(mensaje, FinMensajeSistema):
                if self.contador.eofRecibido(mensaje.clienteId, mensaje.origen):
                    self._agregarEof(mensaje.clienteId)
                    self._intentarFinalizar(mensaje.clienteId)
            elif self.contador.yaProcesado(mensaje.clienteId, mensaje.secuencia):
                logging.info(f"Descarto lote {mensaje.secuencia} de {mensaje.clienteId}: duplicado")
            elif isinstance(mensaje, ClienteMuertoMensajeSistema):
                os.remove(str(mensaje.clienteId))
            else:
                self._procesarData(mensaje)
                self.contador.procesado(mensaje.clienteId, mensaje.secuencia)

            if self.wal.tiempoDeCheckpoint():
                self.wal.guardarEstado(self.clientes, self.contador.state())
            ack()
        except Exception as e:
            logging.info(e)
            nack()

    def iniciar(self):
        latido = Latido(self.colaCuentaProm.connection)
        thread_latido = threading.Thread(target=latido.start, daemon=True)
        thread_latido.start()

        self._recuperarse()

        self.colaCuentaProm.start_consuming(self.procesarMensaje)
        self._close_connections()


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
