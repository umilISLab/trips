#!/bin/sh
# Copy of the ParlaMint 5.0 RelaxNG schemas for validating ParlaMint-IT-CD.
# The only change: ParlaMint fixes <licence> to CC BY 4.0, whereas this corpus
# is CC BY-SA 4.0 (the ShareAlike of dati.camera.it). Everything else is the
# upstream schema, byte for byte.
#   sh convert/make-schema-ccbysa.sh [UPSTREAM_SCHEMA_DIR] [OUT_DIR]
set -e
SRC=${1:-ParlaMint-upstream/Schema}
OUT=${2:-Schema-CCBYSA}
mkdir -p "$OUT"
cp "$SRC"/*.rng "$OUT"/
n=$(grep -c '<value>http://creativecommons.org/licenses/by/4.0/</value>' "$OUT/ParlaMint-TEI.rng")
[ "$n" = 1 ] || { echo "expected one fixed licence value in ParlaMint-TEI.rng, found $n" >&2; exit 1; }
sed -i.orig 's|<value>http://creativecommons.org/licenses/by/4.0/</value>|<value>http://creativecommons.org/licenses/by-sa/4.0/</value>|' "$OUT/ParlaMint-TEI.rng"
rm "$OUT/ParlaMint-TEI.rng.orig"
echo "schemas in $OUT; differences from $SRC:"
diff "$SRC/ParlaMint-TEI.rng" "$OUT/ParlaMint-TEI.rng" || true
