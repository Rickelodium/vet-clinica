#!/usr/bin/env bash
# Re-sincroniza la contraseña del usuario de la aplicación con el valor actual
# del archivo .env.
#
# Por qué existe: MARIADB_USER y MARIADB_PASSWORD sólo se aplican cuando el
# volumen se crea por primera vez. Si después se cambia la contraseña en el
# .env, MariaDB sigue guardando la original y la aplicación arranca con
#   pymysql.err.OperationalError: (1045, "Access denied for user ...")
#
# Uso:  scripts/resync-credenciales.sh

set -euo pipefail

cd "$(dirname "$0")/.."

if [ ! -f .env ]; then
    echo "ERROR: no se encontró el archivo .env en $(pwd)" >&2
    exit 1
fi

set -a
# shellcheck disable=SC1091
. ./.env
set +a

for var in DB_NAME DB_USER DB_PASSWORD DB_ROOT_PASSWORD; do
    if [ -z "${!var:-}" ]; then
        echo "ERROR: falta $var en el archivo .env" >&2
        exit 1
    fi
done

if command -v podman-compose >/dev/null 2>&1; then
    COMPOSE=(podman-compose)
elif command -v docker >/dev/null 2>&1 && docker compose version >/dev/null 2>&1; then
    COMPOSE=(docker compose)
else
    echo "ERROR: no se encontró podman-compose ni docker compose" >&2
    exit 1
fi

# Escapa las comillas simples para incrustar los valores dentro del SQL.
escape_sql() { printf '%s' "$1" | sed "s/'/''/g"; }

SQL=$(cat <<SQL
CREATE USER IF NOT EXISTS '${DB_USER}'@'%' IDENTIFIED BY '$(escape_sql "$DB_PASSWORD")';
ALTER USER '${DB_USER}'@'%' IDENTIFIED BY '$(escape_sql "$DB_PASSWORD")';
GRANT ALL PRIVILEGES ON \`${DB_NAME}\`.* TO '${DB_USER}'@'%';
FLUSH PRIVILEGES;
SQL
)

echo "Re-sincronizando la contraseña de '${DB_USER}'@'%' en la base '${DB_NAME}'..."

if ! "${COMPOSE[@]}" exec -T db mariadb --default-character-set=utf8mb4 -uroot -p"${DB_ROOT_PASSWORD}" <<< "$SQL"; then
    echo >&2
    echo "ERROR: no se pudo entrar como root." >&2
    echo "Si la contraseña de root también cambió, hay que restaurarla a mano:" >&2
    echo "  ${COMPOSE[*]} exec db mariadb -uroot -p'<vieja clave>' -e \"ALTER USER 'root'@'localhost' IDENTIFIED BY '\$\$DB_ROOT_PASSWORD';\"" >&2
    exit 1
fi

echo "Listo. La contraseña de '${DB_USER}' coincide ahora con el .env."
echo "Reiniciá la aplicación para que tome la nueva configuración:"
echo "  ${COMPOSE[*]} restart web"
