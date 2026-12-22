import { describe, it, expect, beforeEach, afterEach, vi } from 'vitest';
import { render, screen, cleanup, act } from '@testing-library/react';
import userEvent from '@testing-library/user-event';
import { MemoryRouter, Route, Routes } from 'react-router';
import { AuthProvider } from '../context/AuthContext';
import ProtectedRoute from '../component/ProtectedRoute';
import Login from '../pages/Login';
import { getDashboardStats } from '../services/api';

beforeEach(() => {
    localStorage.clear();
    vi.restoreAllMocks();
});
afterEach(cleanup);

function mockFetch(status, body) {
    return vi.spyOn(globalThis, 'fetch').mockResolvedValue({
        ok: status < 400,
        status,
        json: async () => body,
    });
}

function renderApp(path = '/login') {
    return render(
        <AuthProvider>
            <MemoryRouter initialEntries={[path]}>
                <Routes>
                    <Route path="/login" element={<Login />} />
                    <Route element={<ProtectedRoute />}>
                        <Route path="/" element={<p>Home page</p>} />
                    </Route>
                </Routes>
            </MemoryRouter>
        </AuthProvider>
    );
}

async function submitLogin(password) {
    const user = userEvent.setup();
    await user.type(screen.getByLabelText('Username or email'), 'nawaf');
    await user.type(screen.getByLabelText('Password'), password);
    await user.click(screen.getByRole('button', { name: 'Login' }));
}

describe('Login page', () => {
    it('logs in through the API and navigates home', async () => {
        const fetchMock = mockFetch(200, { access_token: 'tok', user_id: 1, username: 'nawaf', role: 'staff' });
        renderApp();

        await submitLogin('secret123');

        expect(await screen.findByText('Home page')).toBeInTheDocument();
        const [url, opts] = fetchMock.mock.calls[0];
        expect(url).toContain('/auth/login');
        expect(opts.method).toBe('POST');
        expect(opts.body.get('username')).toBe('nawaf');
        expect(opts.body.get('password')).toBe('secret123');
        expect(JSON.parse(localStorage.getItem('user')).token).toBe('tok');
    });

    it.each([
        [401, 'Invalid username or password'],
        [429, 'Too many failed login attempts. Try again in 15 minute(s).'],
    ])('shows the server detail on HTTP %i and stays on the login page', async (status, detail) => {
        mockFetch(status, { detail });
        renderApp();

        await submitLogin('wrong');

        expect(await screen.findByText(detail)).toBeInTheDocument();
        expect(screen.queryByText('Home page')).not.toBeInTheDocument();
        expect(localStorage.getItem('user')).toBeNull();
    });

    it('returns to the login page when an authenticated call gets a 401', async () => {
        localStorage.setItem('user', JSON.stringify({ token: 'old', username: 'nawaf' }));
        mockFetch(401, { detail: 'Invalid or expire token' });
        renderApp('/');
        expect(screen.getByText('Home page')).toBeInTheDocument();

        await act(async () => {
            await expect(getDashboardStats()).rejects.toThrow();
        });

        expect(await screen.findByRole('button', { name: 'Login' })).toBeInTheDocument();
    });
});
