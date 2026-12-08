const PaginationBar = ({
  currentPage,
  totalItems,
  itemsPerPage,
  noun = 'items',
  totalInDb = null,
  dbLabel = 'Total in MongoDB',
  onPageChange,
}) => {
  const totalPages = Math.max(1, Math.ceil(totalItems / itemsPerPage));
  if (totalItems === 0 || totalPages <= 1) return null;

  const safePage = Math.min(Math.max(1, currentPage), totalPages);
  const start = (safePage - 1) * itemsPerPage + 1;
  const end = Math.min(safePage * itemsPerPage, totalItems);
  const btnStyle = (disabled) => ({
    background: disabled ? 'rgba(255,255,255,0.02)' : 'rgba(255,255,255,0.08)',
    color: disabled ? '#475569' : '#fff',
    border: '1px solid rgba(255,255,255,0.1)',
    borderRadius: '6px',
    padding: '6px 14px',
    cursor: disabled ? 'not-allowed' : 'pointer',
    fontSize: '0.8rem',
  });

  return (
    <div style={{ display: 'flex', justifyContent: 'space-between', alignItems: 'center', marginTop: '1.25rem', flexWrap: 'wrap', gap: '10px', padding: '0 0.25rem' }}>
      <span style={{ fontSize: '0.82rem', color: '#94a3b8' }}>
        Showing {start}–{end} of {totalItems} recent {noun}
        {totalInDb !== null ? ` (${dbLabel}: ${Number(totalInDb).toLocaleString()})` : ''}
      </span>
      <div style={{ display: 'flex', gap: '8px', alignItems: 'center' }}>
        <button
          disabled={safePage === 1}
          onClick={() => onPageChange(Math.max(1, safePage - 1))}
          style={btnStyle(safePage === 1)}
        >
          Previous
        </button>
        <span style={{ padding: '4px 10px', fontSize: '0.82rem', color: '#38bdf8', fontWeight: 600 }}>
          Page {safePage} of {totalPages}
        </span>
        <button
          disabled={safePage >= totalPages}
          onClick={() => onPageChange(Math.min(totalPages, safePage + 1))}
          style={btnStyle(safePage >= totalPages)}
        >
          Next
        </button>
      </div>
    </div>
  );
};

export default PaginationBar;
