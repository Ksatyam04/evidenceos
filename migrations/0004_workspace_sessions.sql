-- Only the credential proof and opaque-token operations cross the identity
-- boundary. The runtime login still has no direct grants on identity tables.
CREATE FUNCTION evidence_issue_preauth(token text)
RETURNS timestamptz LANGUAGE sql SECURITY DEFINER SET search_path FROM CURRENT AS $$
  WITH cleaned AS (
    DELETE FROM preauth_csrf WHERE expires_at <= now()
  )
  INSERT INTO preauth_csrf (token_hash, expires_at)
  VALUES (token, now() + interval '10 minutes')
  RETURNING expires_at;
$$;

CREATE FUNCTION evidence_login_salt(address text, preauth text)
RETURNS text LANGUAGE sql STABLE SECURITY DEFINER SET search_path FROM CURRENT AS $$
  SELECT substring(u.password_hash FROM '^\$argon2id\$v=19\$m=65536,t=3,p=4\$([A-Za-z0-9+/]{22})\$[A-Za-z0-9+/]{43}$')
  FROM users AS u
  JOIN preauth_csrf AS p ON p.token_hash = preauth
  WHERE lower(u.email) = lower(address) AND u.disabled_at IS NULL
    AND p.consumed_at IS NULL AND p.expires_at > statement_timestamp();
$$;

CREATE FUNCTION evidence_create_session(address text, proof text, preauth text,
  previous_token text, new_token text, new_csrf text)
RETURNS integer LANGUAGE plpgsql SECURITY DEFINER SET search_path FROM CURRENT AS $$
DECLARE
  actor uuid;
BEGIN
  UPDATE preauth_csrf SET consumed_at = now()
    WHERE token_hash = preauth AND consumed_at IS NULL AND expires_at > now();
  IF NOT FOUND THEN
    RETURN 403;
  END IF;

  SELECT id INTO actor FROM users
    WHERE lower(email) = lower(address) AND disabled_at IS NULL
      AND password_hash LIKE '$argon2id$v=19$m=65536,t=3,p=4$%'
      AND sha256(convert_to(password_hash, 'UTF8')) = sha256(convert_to(proof, 'UTF8'))
    FOR SHARE;
  IF actor IS NULL THEN
    RETURN 401;
  END IF;

  UPDATE auth_sessions SET revoked_at = now()
    WHERE token_hash = previous_token AND revoked_at IS NULL;
  INSERT INTO auth_sessions (token_hash, user_id, csrf_hash, expires_at)
    VALUES (new_token, actor, new_csrf, now() + interval '8 hours');
  RETURN 200;
END;
$$;

CREATE FUNCTION evidence_session(token text)
RETURNS jsonb LANGUAGE sql STABLE SECURITY DEFINER SET search_path FROM CURRENT AS $$
  SELECT jsonb_build_object(
    'user', jsonb_build_object('id', u.id, 'email', u.email),
    'expires_at', s.expires_at,
    'memberships', (
      SELECT coalesce(jsonb_agg(m ORDER BY m.tenant_name, m.tenant_id), '[]'::jsonb)
      FROM (
        SELECT t.id AS tenant_id, t.name AS tenant_name, u.id AS user_id, ms.role, ms.active
        FROM memberships AS ms JOIN tenants AS t ON t.id = ms.tenant_id
        WHERE ms.user_id = u.id AND ms.active ORDER BY t.name, t.id LIMIT 100
      ) AS m
    )
  )
  FROM auth_sessions AS s JOIN users AS u ON u.id = s.user_id
  WHERE s.token_hash = token AND s.expires_at > statement_timestamp()
    AND s.revoked_at IS NULL AND u.disabled_at IS NULL;
$$;

CREATE FUNCTION evidence_revoke_session(token text, csrf text)
RETURNS boolean LANGUAGE sql SECURITY DEFINER SET search_path FROM CURRENT AS $$
  WITH revoked AS (
    UPDATE auth_sessions AS s SET revoked_at = now()
    WHERE s.token_hash = token AND s.csrf_hash = csrf
      AND s.revoked_at IS NULL AND s.expires_at > now()
    RETURNING 1
  )
  SELECT EXISTS(SELECT 1 FROM revoked);
$$;

REVOKE ALL ON FUNCTION evidence_issue_preauth(text), evidence_login_salt(text, text),
  evidence_create_session(text, text, text, text, text, text), evidence_session(text),
  evidence_revoke_session(text, text) FROM PUBLIC;
GRANT EXECUTE ON FUNCTION evidence_issue_preauth(text), evidence_login_salt(text, text),
  evidence_create_session(text, text, text, text, text, text), evidence_session(text),
  evidence_revoke_session(text, text) TO :"runtime_role";

GRANT SELECT (id, tenant_id, collection_id, title, archived_at)
  ON evidence_investigations TO :"runtime_role";
GRANT SELECT (id, tenant_id, collection_id, name, kind, status)
  ON evidence_evaluation_suites TO :"runtime_role";
