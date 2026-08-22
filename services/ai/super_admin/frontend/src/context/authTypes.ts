export type { AdminProfile } from '../api/types';

export interface TokenResponseLike {
  access_token: string;
  token_type: string;
  expires_in: number;
}
