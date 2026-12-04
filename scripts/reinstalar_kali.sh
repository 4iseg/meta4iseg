#!/usr/bin/env bash
set -euo pipefail

if [[ ${EUID} -ne 0 ]]; then
  echo "Ejecuta este script con sudo: sudo bash /tmp/reinstalar_kali.sh" >&2
  exit 1
fi
if ! id kali >/dev/null 2>&1; then
  echo "No existe el usuario kali; no se borrará nada." >&2
  exit 1
fi
kali_home=$(getent passwd kali | cut -d: -f6)
if [[ "$kali_home" != /home/* || "$kali_home" == /home/ ]]; then
  echo "La ruta del usuario kali no es la esperada: $kali_home" >&2
  exit 1
fi

paths=(
  "$kali_home/meta4iseg"
  "$kali_home/meta4iseg-actual"
  "$kali_home/foquita"
  "$kali_home/Desktop/meta4iseg"
  "$kali_home/Desktop/meta4iseg-actual"
  "$kali_home/Desktop/foquita"
  "$kali_home/.cache/meta4iseg"
  "$kali_home/.cache/foquita"
  "/root/.cache/meta4iseg"
  "/root/.cache/foquita"
  "$kali_home/Descargas/meta4iseg-kali.zip"
  "$kali_home/Descargas/foquita-kali.zip"
  "$kali_home/Downloads/meta4iseg-kali.zip"
  "$kali_home/Downloads/foquita-kali.zip"
)
existing=()
for path in "${paths[@]}"; do
  if [[ -e "$path" || -L "$path" ]]; then existing+=("$path"); fi
done
if ((${#existing[@]})); then
  echo "Se eliminarán estas copias anteriores (incluidos sus informes locales):"
  printf '  %s\n' "${existing[@]}"
  read -r -p "Escribe BORRAR para continuar: " answer
  if [[ "$answer" != BORRAR ]]; then
    echo "Cancelado; no se ha borrado nada."
    exit 0
  fi
  for path in "${existing[@]}"; do rm -rf -- "$path"; done
else
  echo "No se encontraron copias anteriores en las rutas conocidas."
fi

cd "$kali_home"
runuser -u kali -- git clone https://github.com/4iseg/meta4iseg.git "$kali_home/meta4iseg"
echo "Instalación limpia: $kali_home/meta4iseg"
echo "Abre una terminal como kali y ejecuta: cd $kali_home/meta4iseg && python3 meta4iseg.py"
