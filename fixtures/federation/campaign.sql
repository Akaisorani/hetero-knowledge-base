-- Synthetic, integer cents. Use a fresh test database.
CREATE TABLE campaign_sales AS
SELECT i AS sale_id, (1+(i*7919)%8192)::bigint AS owner_id,
       (i%31)::bigint AS region_id, (i%13)::bigint AS channel_id,
       (1+i%12)::bigint AS month_id,
       CASE WHEN i%97=0 THEN NULL WHEN i%31=7 AND i%12=11 THEN 80000
            ELSE 1000+i%6000 END::bigint AS amount
FROM generate_series(1::bigint,1000000) g(i);
CREATE INDEX ON campaign_sales(owner_id);
ANALYZE campaign_sales;
