/**
 * DlsiteIcon: brand glyph for DLsite.
 *
 * Single `currentColor` `<svg>` in a 24x24 viewBox (same contract as
 * `GameVaultIcon`), rendering a bold geometric "DL" emblem so it stays
 * legible at 14-18px in QAM store rows, library chips, and the Steam Store
 * ownership ribbon (`storeIconSpecs`).
 */
import { FC, ComponentPropsWithoutRef } from "react";

export interface DlsiteIconProps extends ComponentPropsWithoutRef<"svg"> {
  size?: number | string;
  color?: string;
}

export const DlsiteIcon: FC<DlsiteIconProps> = ({
  size = "1em",
  color,
  style,
  ...props
}) => (
  <svg
    xmlns="http://www.w3.org/2000/svg"
    viewBox="0 0 24 24"
    width={size}
    height={size}
    fill="currentColor"
    style={{ color, ...style }}
    {...props}
  >
    <path
      fillRule="evenodd"
      d="M4 2h16a2 2 0 0 1 2 2v16a2 2 0 0 1-2 2H4a2 2 0 0 1-2-2V4a2 2 0 0 1 2-2zm1.5 5v10h4.2c3.1 0 5.1-2 5.1-5s-2-5-5.1-5H5.5zm2.4 2.1h1.7c1.6 0 2.7 1.1 2.7 2.9s-1.1 2.9-2.7 2.9H7.9V9.1zm7.9-2.1v10h5.4v-2.2h-3V7h-2.4z"
    />
  </svg>
);
