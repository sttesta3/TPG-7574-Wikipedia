import os
import uuid
import socket
import signal
import logging
import threading
from wal import Wal
import multiprocessing
from latido import Latido
from middleware import MessageMiddlewareQueue
from protocolo.mensajesGateway import sendRespuesta
from protocolo.mensajesCliente import recvMensaje, FinMensaje
from protocolo.mensajesSistema import FinMensajeSistema, LoteDataMensajeSistema, recvMensajeSistema, ClienteMuertoMensajeSistema

GATEWAYHOST = os.environ["GATEWAYHOST"]
LATIDOPORT = int(os.environ["LATIDOPORT"])
GATEWAYPORT = int(os.environ["GATEWAYPORT"])

MOMHOST = os.environ["MOMHOST"]
COLADATOS = os.environ["COLADATOS"]
COLARESPUESTAS = os.environ["COLARESPUESTAS"]
TOTALCLASIFICADORES = int(os.environ["TOTALCLASIFICADORES"])

TOTALIMGEOF = int(os.environ["TOTALIMGEOF"])
TOTALTOPEOF = int(os.environ["TOTALTOPEOF"])
TOTALCLASIFEOF = int(os.environ["TOTALCLASIFEOF"])
TOTALAGRTOPEOF = int(os.environ["TOTALAGRTOPEOF"])
TOTALCUENTAPROMEOF = int(os.environ["TOTALCUENTAPROMEOF"])
TOTAL_EOFS_ESPERADOS = TOTALCLASIFEOF + TOTALIMGEOF + TOTALAGRTOPEOF + TOTALTOPEOF + TOTALCUENTAPROMEOF

LOTE = int(os.environ["LOTE"])

# Cada cliente se guarda como [socket]
SOCKET = 0

def manejarPeticion(clienteId: uuid, clientSocket: socket.socket) -> None:    
    logging.debug(f"manejando cliente {clienteId}")
    try:
        colasDatos = [MessageMiddlewareQueue(MOMHOST, COLADATOS + "_" + str(i)) for i in range(TOTALCLASIFICADORES)]
        
        eof = False
        contador_mensajes = 0
        while not eof:
            mensaje = recvMensaje(clientSocket)
            if mensaje is None:
                logging.debug(f"EOF de {clienteId}")
                eof = True
                for cola in colasDatos:
                    cola.send(FinMensajeSistema(clienteId, contador_mensajes).aBytes())
            else:
                contador_mensajes += 1
                particion = (clienteId.int + contador_mensajes) % TOTALCLASIFICADORES
                colasDatos[particion].send(LoteDataMensajeSistema(clienteId, mensaje, contador_mensajes).aBytes())
    except socket.error:
        for cola in colasDatos:
            cola.send(ClienteMuertoMensajeSistema(clienteId).aBytes())
    except Exception as e:
        print(e)
        logging.warning(e)
    finally:
        for cola in colasDatos:
            cola.close()


def manejarRespuesta(clientes: dict) -> None:
    logging.basicConfig(level=logging.INFO)
    colaRespuestas = MessageMiddlewareQueue(MOMHOST, COLARESPUESTAS)
    respuestasVistas = {}
    finesRecibidos = {}
    def _consumirRespuesta(message: bytes, ack, nack):
        try:
            respuesta = recvMensajeSistema(message)
            clienteId = respuesta.clienteId
            if clienteId not in clientes:
                logging.debug(f"Descarto respuesta de {clienteId}: cliente ya finalizado")
                ack()
                return
            clienteSocket = clientes[clienteId][SOCKET]

            logging.debug(f"Respuesta {clienteId}")
            if isinstance(respuesta, FinMensajeSistema):
                fines = finesRecibidos.setdefault(clienteId, set())
                if respuesta.origen in fines:
                    logging.debug(f"Descarto Fin duplicado de {respuesta.origen} para {clienteId}")
                else:
                    fines.add(respuesta.origen)
                    if len(fines) == TOTAL_EOFS_ESPERADOS:
                        FinMensaje(clienteSocket).send()
                        logging.debug(f"Cliente {clienteId} finalizado")
                        del clientes[clienteId]
                        finesRecibidos.pop(clienteId, None)
                        respuestasVistas.pop(clienteId, None)
            else:
                vistas = respuestasVistas.setdefault(clienteId, set())
                if respuesta.idRespuesta in vistas:
                    logging.debug(f"Descarto respuesta duplicada {respuesta.idRespuesta} de {clienteId}")
                else:
                    sendRespuesta(clienteSocket, respuesta.aRespuestaGateway())
                    vistas.add(respuesta.idRespuesta)
            ack()
        except Exception as e:
            logging.error(e)
            nack()
        
    colaRespuestas.start_consuming(_consumirRespuesta)


def recuperar(wal: Wal):
    try:
        colasDatos = [MessageMiddlewareQueue(MOMHOST, COLADATOS + "_" + str(i)) for i in range(TOTALCLASIFICADORES)]

        for clienteBytes in wal.recuperarMensajes():
            clienteId = uuid.UUID(bytes = clienteBytes)
            for cola in colasDatos:
                cola.send(ClienteMuertoMensajeSistema(clienteId).aBytes())
    except Exception as e:
        print(e)
        logging.warning(e)
    finally:
        for cola in colasDatos:
            cola.close()


def iniciar():
    wal = Wal()

    recuperar(wal)

    with multiprocessing.Manager() as manager:
        # TODO: unico dato en memoria (se puede caer el gateway??)
        clientes = manager.dict()
        sigtermRecivida = manager.Value("c_short", 0)
        with multiprocessing.Pool(processes=os.process_cpu_count()) as processes_pool:
            processes_pool.apply_async(manejarRespuesta, args=(clientes,))

            with socket.socket(socket.AF_INET, socket.SOCK_STREAM) as serverSocket:
                serverSocket.bind(("0.0.0.0", GATEWAYPORT))
                serverSocket.listen()
                signal.signal(signal.SIGTERM, lambda signum, frame: manejarSigterm(clientes, serverSocket, sigtermRecivida))
                while True:
                    try:
                        clientSocket, clientAddress = serverSocket.accept()
                        if clientAddress[0] == '127.0.0.1':
                            continue
                        else: 
                            clientId = uuid.uuid4()
                            clientes[clientId] = [clientSocket]

                            wal.guardarMensaje(clientId.bytes)
                            
                            processes_pool.apply_async(manejarPeticion, args=(clientId, clientSocket))
                    except socket.error:
                        if sigtermRecivida.value == 0:
                            return 1
                        else:
                            return 0
                    except Exception as e:
                        logging.warning(e)
                        return 2
    return 0


def manejarSigterm(clientes: dict, serverSocket: socket.socket, sigtermRecivida) -> None:
    sigtermRecivida.value = 1
    serverSocket.shutdown(socket.SHUT_RDWR)
    for cliente in clientes.values():
        cliente.shutdown(socket.SHUT_RDWR)


def main() -> None:
    logging.basicConfig(level=logging.debug)

    latido = Latido()
    thread_latido = threading.Thread(target=latido.start, daemon=True)
    thread_latido.start()

    iniciar()
    thread_latido.join()


if __name__ == "__main__":
    main()
