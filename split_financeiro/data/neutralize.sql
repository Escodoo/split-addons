-- Copia neutralizada (staging): nao publicar no BigQuery nem sincronizar o site.
UPDATE split_bigquery_config
   SET publicar_automatico = false,
       sincronizar_site = false;
