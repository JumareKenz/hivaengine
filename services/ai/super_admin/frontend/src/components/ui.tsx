import type { ReactNode } from 'react';

export function Card({ children, className = '' }: { children: ReactNode; className?: string }) {
  return (
    <div className={`rounded-2xl border border-slate-200/80 bg-white p-5 shadow-sm ${className}`}>
      {children}
    </div>
  );
}

export function PageHeader({
  title,
  description,
  action,
}: {
  title: string;
  description?: string;
  action?: ReactNode;
}) {
  return (
    <div className="flex flex-wrap items-start justify-between gap-3 border-b border-slate-200 pb-5">
      <div>
        <h1 className="text-2xl font-semibold tracking-tight text-slate-900">{title}</h1>
        {description && <p className="mt-1 text-sm text-slate-500">{description}</p>}
      </div>
      {action}
    </div>
  );
}

export function StatCard({
  label,
  value,
  sub,
  tone = 'default',
  icon,
}: {
  label: string;
  value: ReactNode;
  sub?: ReactNode;
  tone?: 'default' | 'good' | 'bad' | 'gold';
  icon?: ReactNode;
}) {
  const valueTone =
    tone === 'good' ? 'text-brand-600' : tone === 'bad' ? 'text-rose-600' : tone === 'gold' ? 'text-gold-500' : 'text-slate-900';
  return (
    <Card>
      <div className="flex items-center justify-between">
        <div className="text-sm font-medium text-slate-500">{label}</div>
        {icon && <div className="text-slate-300">{icon}</div>}
      </div>
      <div className={`mt-1.5 text-2xl font-semibold tabular-nums ${valueTone}`}>{value}</div>
      {sub && <div className="mt-1 text-xs text-slate-400">{sub}</div>}
    </Card>
  );
}

export function Badge({ tone, children }: { tone: 'good' | 'bad' | 'neutral' | 'warn' | 'gold'; children: ReactNode }) {
  const cls = {
    good: 'bg-brand-50 text-brand-600',
    bad: 'bg-rose-100 text-rose-700',
    warn: 'bg-amber-100 text-amber-700',
    neutral: 'bg-slate-100 text-slate-600',
    gold: 'bg-gold-50 text-gold-600',
  }[tone];
  return <span className={`inline-flex items-center rounded-full px-2.5 py-0.5 text-xs font-medium ${cls}`}>{children}</span>;
}

export function Button({
  children,
  onClick,
  variant = 'primary',
  disabled,
  type = 'button',
  className = '',
}: {
  children: ReactNode;
  onClick?: () => void;
  variant?: 'primary' | 'secondary' | 'danger' | 'gold';
  disabled?: boolean;
  type?: 'button' | 'submit';
  className?: string;
}) {
  const cls = {
    primary: 'bg-brand-600 text-white hover:bg-brand-700',
    secondary: 'bg-slate-100 text-slate-700 hover:bg-slate-200',
    danger: 'bg-rose-600 text-white hover:bg-rose-700',
    gold: 'bg-gold-500 text-white hover:bg-gold-600',
  }[variant];
  return (
    <button
      type={type}
      onClick={onClick}
      disabled={disabled}
      className={`rounded-lg px-3.5 py-2 text-sm font-medium transition-colors disabled:cursor-not-allowed disabled:opacity-50 ${cls} ${className}`}
    >
      {children}
    </button>
  );
}

export function Table({ children }: { children: ReactNode }) {
  return (
    <div className="overflow-x-auto rounded-xl border border-slate-200">
      <table className="w-full min-w-[600px] text-left text-sm">{children}</table>
    </div>
  );
}

export function Bar({ label, value, max, formatValue }: { label: string; value: number; max: number; formatValue?: (v: number) => string }) {
  const pct = max > 0 ? Math.min(100, (value / max) * 100) : 0;
  return (
    <div className="flex items-center gap-3">
      <div className="w-32 shrink-0 truncate text-xs text-slate-500" title={label}>
        {label}
      </div>
      <div className="h-2.5 flex-1 rounded-full bg-slate-100">
        <div className="h-2.5 rounded-full bg-gradient-to-r from-brand-600 to-brand-500" style={{ width: `${pct}%` }} />
      </div>
      <div className="w-16 shrink-0 text-right text-xs font-medium tabular-nums text-slate-600">
        {formatValue ? formatValue(value) : value}
      </div>
    </div>
  );
}

export function ConfirmButton({
  label,
  confirmLabel,
  onConfirm,
}: {
  label: string;
  confirmLabel: string;
  onConfirm: () => void;
}) {
  return (
    <button
      className="rounded-lg bg-rose-50 px-3.5 py-2 text-sm font-medium text-rose-700 hover:bg-rose-100"
      onClick={() => {
        if (window.confirm(confirmLabel)) onConfirm();
      }}
    >
      {label}
    </button>
  );
}

export function Spinner() {
  return (
    <div className="flex items-center justify-center py-12">
      <div className="h-6 w-6 animate-spin rounded-full border-2 border-slate-300 border-t-brand-600" />
    </div>
  );
}

export function ErrorNote({ message }: { message: string }) {
  return (
    <div className="rounded-lg border border-rose-200 bg-rose-50 px-4 py-3 text-sm text-rose-700">
      {message}
    </div>
  );
}

export function InfoNote({ message }: { message: string }) {
  return (
    <div className="rounded-lg border border-gold-100 bg-gold-50 px-4 py-3 text-sm text-gold-600">
      {message}
    </div>
  );
}
