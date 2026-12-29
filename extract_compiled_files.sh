OUTPUT_DIR="../msa-nose/train-ticket-compiled"
# Crear el directorio de salida si no existe
mkdir -p "$OUTPUT_DIR"
# Listar todos los contenedores en ejecución
echo "Obteniendo lista de contenedores en ejecución..."
containers=$(docker ps --format "{{.ID}} {{.Names}}")
# Iterar sobre cada contenedor
echo "Extrayendo archivos compilados de los contenedores..."
while IFS= read -r container; do
    container_id=$(echo "$container" | awk '{print $1}')
    container_name=$(echo "$container" | awk '{print $2}')
    # Buscar la carpeta /app dentro del contenedor
    echo "Verificando el contenedor: $container_name ($container_id)..."
    if docker exec "$container_id" test -d /app; then
        # Crear un subdirectorio para este contenedor
        container_output_dir="$OUTPUT_DIR/$container_name"
        mkdir -p "$container_output_dir"
        # Copiar los archivos de /app al directorio de salida
        echo "Copiando archivos desde /app del contenedor $container_name..."
        docker cp "$container_id:/app" "$container_output_dir"
    else
        echo "No se encontró la carpeta /app en el contenedor $container_name."
    fi
done <<< "$containers"
echo "Proceso completado. Los archivos compilados se encuentran en: $OUTPUT_DIR"
