SHELL := /bin/bash
PWD := $(shell pwd)

up:
	docker compose -f docker-compose.yaml build nodo-base
	mkdir -p output
	COMPOSE_HTTP_TIMEOUT=300 docker compose -f docker-compose.yaml up --build --remove-orphans --detach
	docker compose -f docker-compose.yaml logs --follow
.PHONY: up

down:
	docker compose -f docker-compose.yaml stop -t 5
	docker compose -f docker-compose.yaml down -v
.PHONY: down

logs:
	docker compose -f docker-compose.yaml logs --follow
.PHONY: logs

VENV := .venv
PYTHON := $(VENV)/bin/python

$(PYTHON):
	python3 -m venv $(VENV)
	$(PYTHON) -m pip install --timeout 120 pandas pyarrow nltk pyyaml

venv: $(PYTHON)
.PHONY: venv

test: $(PYTHON)
	docker compose -f docker-compose.yaml build nodo-base
	mkdir -p output
	rm ./output/test*.csv -f
	COMPOSE_HTTP_TIMEOUT=300 docker compose -f docker-compose.yaml up --build --remove-orphans --detach
	PYTHONPATH="$(PWD)/src/common" $(PYTHON) ./verify_output.py; EXIT_CODE=$$?; \
	exit $$EXIT_CODE
.PHONY: test

scenario:
	@read -p "Nombre del archivo de salida (ej. docker-compose-scenarioX.yaml): " archivo; \
	read -p "Cantidad de clientes: " cliente; \
	read -p "Cantidad de lote: " lote; \
	read -p "Cantidad de clasificadores: " clasif; \
	read -p "Cantidad de descargadores de imágenes: " imgDesc; \
	read -p "Cantidad de transformadores (transfor): " transfor; \
	read -p "Cantidad de promedio: " prom; \
	read -p "Cantidad de cuenta promedio: " contProm; \
	read -p "Cantidad de sum top: " sumTop; \
	read -p "Cantidad de agregador top : " agrTop; \
	read -p "Cantidad de join top : " joinTop; \
	bash generate_docker_compose.sh "$$archivo" "$$cliente" "$$lote" "$$clasif" "$$imgDesc" "$$transfor" "$$prom" "$$contProm" "$$sumTop" "$$agrTop" "$$joinTop"
.PHONY: build

switch:
	@read -p "Ingresar nombre de archivo a utilizar: " option;       \
	cp ./$${option} docker-compose.yaml
	
.PHONY: switch
