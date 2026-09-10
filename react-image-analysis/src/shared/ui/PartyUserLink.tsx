import { useEffect, useState } from 'react';
import { Link } from 'react-router-dom';
import type { DbKey } from '@/types';
import { getRow } from '@/api/console';

export default function PartyUserLink({ db, partyId }: { db: DbKey; partyId: unknown }) {
  const [username, setUsername] = useState<string>('');
  const [href, setHref] = useState<string>('');

  useEffect(() => {
    if (partyId == null || partyId === '') return;
    let alive = true;
    getRow(db, 'party', String(partyId))
      .then((party) => {
        if (!alive) return;
        const uname = String(party.username ?? '');
        setUsername(uname || `#${partyId}`);
        if (!uname) return;
        const type = String(party.party_type_code ?? '');
        const workspace = type === 'DEALER' ? 'cas-dealer' : 'cas-customer';
        setHref(`/workspace/${workspace}/${uname}`);
      })
      .catch(() => { if (alive) setUsername(`#${partyId}`); });
    return () => { alive = false; };
  }, [db, partyId]);

  if (!username) return <span className="text-slate-300">—</span>;
  if (!href) return <>{username}</>;
  return (
    <Link to={href} className="text-blue-700 font-semibold hover:underline" onClick={(e) => e.stopPropagation()}>
      {username}
    </Link>
  );
}
