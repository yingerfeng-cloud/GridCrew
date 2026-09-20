#!/bin/bash
set -euo pipefail

: "${KC_BOOTSTRAP_ADMIN_USERNAME:?KC_BOOTSTRAP_ADMIN_USERNAME is required}"
: "${KC_BOOTSTRAP_ADMIN_PASSWORD:?KC_BOOTSTRAP_ADMIN_PASSWORD is required}"
: "${GRIDCREW_OIDC_CLIENT_SECRET:?GRIDCREW_OIDC_CLIENT_SECRET is required}"
: "${GRIDCREW_KEYCLOAK_SERVICE_CLIENT_SECRET:?GRIDCREW_KEYCLOAK_SERVICE_CLIENT_SECRET is required}"
: "${GRIDCREW_KEYCLOAK_DENIED_SERVICE_CLIENT_SECRET:?GRIDCREW_KEYCLOAK_DENIED_SERVICE_CLIENT_SECRET is required}"
: "${GRIDCREW_KEYCLOAK_LOCAL_ADMIN_PASSWORD:?GRIDCREW_KEYCLOAK_LOCAL_ADMIN_PASSWORD is required}"
: "${GRIDCREW_KEYCLOAK_LOCAL_MEMBER_PASSWORD:?GRIDCREW_KEYCLOAK_LOCAL_MEMBER_PASSWORD is required}"

KCADM=/opt/keycloak/bin/kcadm.sh
KCADM_CONFIG=/tmp/gridcrew-kcadm.config
SERVER=http://keycloak:8080
REALM=gridcrew-local

"$KCADM" config credentials \
  --config "$KCADM_CONFIG" \
  --server "$SERVER" \
  --realm master \
  --user "$KC_BOOTSTRAP_ADMIN_USERNAME" \
  --password "$KC_BOOTSTRAP_ADMIN_PASSWORD"

"$KCADM" get "realms/$REALM" --config "$KCADM_CONFIG" >/dev/null
"$KCADM" update "realms/$REALM" --config "$KCADM_CONFIG" \
  -s enabled=true -s sslRequired=NONE
"$KCADM" update "clients/11000000-0000-4000-8000-000000000002" \
  --config "$KCADM_CONFIG" -r "$REALM" -s "secret=$GRIDCREW_OIDC_CLIENT_SECRET"
"$KCADM" update "clients/11000000-0000-4000-8000-000000000003" \
  --config "$KCADM_CONFIG" -r "$REALM" \
  -s "secret=$GRIDCREW_KEYCLOAK_SERVICE_CLIENT_SECRET"
if ! "$KCADM" get "clients/11000000-0000-4000-8000-000000000004" \
  --config "$KCADM_CONFIG" -r "$REALM" >/dev/null 2>&1; then
  "$KCADM" create clients --config "$KCADM_CONFIG" -r "$REALM" \
    -s id=11000000-0000-4000-8000-000000000004 \
    -s clientId=gridcrew-local-service-denied \
    -s name="GridCrew unmapped service negative fixture" \
    -s enabled=true -s publicClient=false -s standardFlowEnabled=false \
    -s directAccessGrantsEnabled=false -s serviceAccountsEnabled=true \
    -s protocol=openid-connect \
    -s 'protocolMappers=[{"name":"gridcrew-api-audience","protocol":"openid-connect","protocolMapper":"oidc-audience-mapper","consentRequired":false,"config":{"included.client.audience":"gridcrew-api","id.token.claim":"false","access.token.claim":"true"}}]'
fi
"$KCADM" update "clients/11000000-0000-4000-8000-000000000004" \
  --config "$KCADM_CONFIG" -r "$REALM" \
  -s "secret=$GRIDCREW_KEYCLOAK_DENIED_SERVICE_CLIENT_SECRET"
"$KCADM" set-password --config "$KCADM_CONFIG" -r "$REALM" \
  --username local-admin --new-password "$GRIDCREW_KEYCLOAK_LOCAL_ADMIN_PASSWORD"
"$KCADM" set-password --config "$KCADM_CONFIG" -r "$REALM" \
  --username local-member --new-password "$GRIDCREW_KEYCLOAK_LOCAL_MEMBER_PASSWORD"

"$KCADM" get "clients/11000000-0000-4000-8000-000000000002" \
  --config "$KCADM_CONFIG" -r "$REALM" >/dev/null
"$KCADM" get "clients/11000000-0000-4000-8000-000000000003/service-account-user" \
  --config "$KCADM_CONFIG" -r "$REALM" --fields id
"$KCADM" get "clients/11000000-0000-4000-8000-000000000004/service-account-user" \
  --config "$KCADM_CONFIG" -r "$REALM" >/dev/null
