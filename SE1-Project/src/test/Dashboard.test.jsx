import { describe, it, expect, beforeEach, afterEach, vi } from 'vitest';
import { render, screen, cleanup } from '@testing-library/react';
import userEvent from '@testing-library/user-event';
import Dashboard from '../pages/Dashboard';
import { getSchedules, createPassenger, getPassengerByNationalId, bookTicket } from '../services/api';

vi.mock('../services/api', () => ({
    getSchedules: vi.fn(),
    createPassenger: vi.fn(),
    getPassengerByNationalId: vi.fn(),
    bookTicket: vi.fn(),
}));
vi.mock('../component/Navbar', () => ({ default: () => null }));

const schedule = {
    id: 7,
    train_name: 'Express 101',
    train_type: 'High Speed',
    origin: 'Riyadh',
    destination: 'Jeddah',
    departure_date: '2030-01-15',
    departure_time: '08:00:00',
    arrival_time: '12:00:00',
    ticket_price: 150,
    available_seats: 20,
    total_seats: 200,
};

const confirmation = {
    message: 'Ticket booked successfully',
    booking_reference: 'TRN-ABC123',
    passenger_name: 'Sara Ali',
    train_name: 'Express 101',
    origin: 'Riyadh',
    destination: 'Jeddah',
    departure_date: '2030-01-15',
    departure_time: '08:00:00',
    price_paid: 150,
    remaining_seats: 19,
};

beforeEach(() => {
    vi.resetAllMocks();
    getSchedules.mockResolvedValue({ items: [schedule] });
    getPassengerByNationalId.mockResolvedValue({ id: 3 });
    bookTicket.mockResolvedValue(confirmation);
});
afterEach(cleanup);

async function selectAndSubmit() {
    const user = userEvent.setup();
    render(<Dashboard />);
    await user.click(await screen.findByRole('button', { name: 'Book Now' }));
    await user.type(screen.getByLabelText('Full Name *'), 'Sara Ali');
    await user.type(screen.getByLabelText('National ID (10 digits) *'), '1234567890');
    await user.type(screen.getByLabelText('Phone Number *'), '0501234567');
    await user.click(screen.getByRole('button', { name: /Book Ticket/ }));
}

describe('Dashboard booking flow', () => {
    it('renders the available schedules', async () => {
        render(<Dashboard />);

        expect(await screen.findByText('Riyadh → Jeddah')).toBeInTheDocument();
        expect(screen.getByText('20 / 200 seats available')).toBeInTheDocument();
        expect(getSchedules).toHaveBeenCalledWith({ available_only: true, per_page: 50 });
    });

    it('books for an existing passenger and shows the booking reference', async () => {
        await selectAndSubmit();

        expect(await screen.findByText('TRN-ABC123')).toBeInTheDocument();
        expect(getPassengerByNationalId).toHaveBeenCalledWith('1234567890');
        expect(createPassenger).not.toHaveBeenCalled();
        expect(bookTicket).toHaveBeenCalledWith(3, 7);
        expect(getSchedules).toHaveBeenCalledTimes(2);
    });

    it('creates a new passenger first when the national ID lookup fails', async () => {
        getPassengerByNationalId.mockRejectedValue(new Error('Passenger not found'));
        createPassenger.mockResolvedValue({ id: 11 });

        await selectAndSubmit();

        expect(await screen.findByText('TRN-ABC123')).toBeInTheDocument();
        expect(createPassenger).toHaveBeenCalledWith({
            full_name: 'Sara Ali',
            national_id: '1234567890',
            phone: '0501234567',
            email: undefined,
        });
        expect(bookTicket).toHaveBeenCalledWith(11, 7);
    });

    it('shows a booking error from the API and keeps the form', async () => {
        bookTicket.mockRejectedValue(new Error('No seats available'));

        await selectAndSubmit();

        expect(await screen.findByText('No seats available')).toBeInTheDocument();
        expect(screen.queryByText('Booking Confirmed!')).not.toBeInTheDocument();
        expect(screen.getByRole('button', { name: /Book Ticket/ })).toBeEnabled();
    });
});
