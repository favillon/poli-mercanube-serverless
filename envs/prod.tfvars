# AWS real, cuenta de producción (aplicado solo tras aprobación manual).
ambiente         = "prod"
usar_emulador    = false
regiones_replica = ["us-west-2"] # DynamoDB Global Tables: recuperación regional
throttle_rate    = 50            # Calibrado con la prueba de carga (sección 3)
throttle_burst   = 100
cuota_diaria     = 50000
concurrencia_reservada = {
  "crear-pedido"     = 100 # Cupo garantizado para la ruta crítica del pico
  "consultar-pedido" = 50
  "notificar"        = 10
}
