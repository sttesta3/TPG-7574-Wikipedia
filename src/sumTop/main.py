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
from protocolo.mensajesSistema import recvMensajeSistema, FinMensajeSistema, PalabrasLoteMensajeSistema, PalabrasMensajeSistema, ClienteMuertoMensajeSistema


MOMHOST = os.environ["MOMHOST"]
COLASUMTOP = os.environ["COLASUMTOP"]
COLATOPPARCIAL = os.environ["COLATOPPARCIAL"]
TOTALTOPPARCIAL = int(os.environ["TOTALTOPPARCIAL"])
TOTALTRANSFORMADORES = int(os.environ["TOTALTRANSFORMADORES"])

ID = os.environ["ID"]

CANT_LENGUAJES = 2


class SumTop:
    def __init__(self):
        self.colaSumTop = MessageMiddlewareQueue(MOMHOST, COLASUMTOP + "_" + ID)
        self.colaTopParcial = [MessageMiddlewareQueue(MOMHOST, COLATOPPARCIAL + "_" + str(i)) for i in range(TOTALTOPPARCIAL)]

        self.contador = contadorEof(TOTALTRANSFORMADORES)

        self.clientes: dict[uuid.UUID, dict[int, dict[str, int]]] = {}
        self.wal = Wal()


    def _procesarData(self, mensajes: PalabrasLoteMensajeSistema) -> None:
        clienteId = mensajes.clienteId
        if clienteId not in self.clientes:
            self.clientes[clienteId] = {}

        for mensaje in mensajes.mensajes:
            if mensaje.lenguaje not in self.clientes[clienteId]:
                self.clientes[clienteId][mensaje.lenguaje] = {}

            for clave, valor in mensaje.palabras.items():
                self.clientes[clienteId][mensaje.lenguaje][clave] = self.clientes[clienteId][mensaje.lenguaje].get(clave, 0) + valor


    def _finalizarCliente(self, clienteId) -> None:
        palabrasCliente = self.clientes.pop(clienteId, {})

        nodos = [{} for _ in range(TOTALTOPPARCIAL)]
        for lenguaje, palabras in palabrasCliente.items():
            for clave, valor in palabras.items():
                i = int.from_bytes(clave.encode("UTF-8")) % TOTALTOPPARCIAL
                nodos[i][lenguaje] = nodos[i].get(lenguaje, {})
                nodos[i][lenguaje][clave] = (nodos[i][lenguaje].get(clave, 0) + valor)

        for i in range(TOTALTOPPARCIAL):
            for lenguaje, palabras in nodos[i].items():
                secuencia = int(ID) * CANT_LENGUAJES + int(lenguaje) # La secuencia identifica (nodo, lenguaje), para que el agregador descarte parciales duplicados
                parcial = PalabrasLoteMensajeSistema(clienteId=clienteId, mensajes=[PalabrasMensajeSistema(palabras=palabras, url="", lenguaje=int(lenguaje))], secuencia=secuencia)
                self.colaTopParcial[i].send(parcial.aBytes())
            self.colaTopParcial[i].send(FinMensajeSistema(clienteId, origen=int(ID)).aBytes())

        logging.debug(f"Mando parciales y EOF de {clienteId}")


    def _abortarCliente(self, clienteId, bytes: bytes) -> None:
        self.clientes.pop(clienteId, None)
        for cola in self.colaTopParcial:
            cola.send(bytes)
        self.contador.finalizar(clienteId)


    def _procesarMensaje(self, bytes: bytes):
        mensaje = recvMensajeSistema(bytes)
        if self.contador.yaFinalizado(mensaje.clienteId):
            logging.debug(f"Descarto mensaje de {mensaje.clienteId}: cliente ya finalizado")
        elif isinstance(mensaje, FinMensajeSistema):
            if self.contador.eofRecibido(mensaje.clienteId, mensaje.origen):
                self._finalizarCliente(mensaje.clienteId)
                self.contador.finalizar(mensaje.clienteId)
        elif isinstance(mensaje, ClienteMuertoMensajeSistema):
            self._abortarCliente(mensaje.clienteId, bytes)
        elif self.contador.yaProcesado(mensaje.clienteId, mensaje.secuencia):
            logging.debug(f"Descarto lote {mensaje.secuencia} de {mensaje.clienteId}: duplicado")
        else:
            self.contador.procesado(mensaje.clienteId, mensaje.secuencia)
            self._procesarData(mensaje)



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
            self.clientes, contador = self.wal.recuperarEstado()
            self.contador.load_state(contador)

            for logBytes in self.wal.recuperarMensajes():
                self._procesarMensaje(logBytes)

        except Exception as e:
            print(e)
            print(traceback.format_exc())


    def iniciar(self):
        latido = Latido(self.colaSumTop.connection)
        thread_latido = threading.Thread(target=latido.start, daemon=True)
        thread_latido.start()

        self._recuperarse()

        self.colaSumTop.start_consuming(self.procesarMensaje)
        self._close_connections()
        
        thread_latido.join()


    def manejarSigterm(self) -> None:
        self.colaSumTop.remote_stop()


    def _close_connections(self):
        self.colaSumTop.close()
        for i in range(TOTALTOPPARCIAL):
            self.colaTopParcial[i].close()


def main() -> int:
    logging.basicConfig(level=logging.INFO)
    sumTop = SumTop()
    signal.signal(signal.SIGTERM, lambda signum, frame: sumTop.manejarSigterm())
    sumTop.iniciar()
    return 0


if __name__ == "__main__":
    main()
